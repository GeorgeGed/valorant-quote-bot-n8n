from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import collect_batches  # noqa: E402


def accept_test_batch(path):
    return json.loads(Path(path).read_text(encoding="utf-8")), set()


def test_final_collection_rechecks_cached_ranked_and_cross_game_cards(
        tmp_path, monkeypatch):
    batch = tmp_path / "c-tenz-old-code.json"
    out = tmp_path / "sep09.json"
    batch.write_text(json.dumps({
        "streamer": "tenz",
        "quotes": [
            {
                "verbatimQuote": "I think we lost them the minute we loaded into the game",
                "leadIn": "team's mindset from the start",
                "shelfLife": "hours",
                "_rank": 2.0,
            },
            {
                "verbatimQuote": "This is why Counter Strike players are better bro",
                "leadIn": "the resilience of Counter Strike players",
                "shelfLife": "weeks",
                "_rank": 2.0,
            },
            {
                "verbatimQuote": (
                    "Split should be removed because the B site choke makes "
                    "attacking compositions too predictable"
                ),
                "leadIn": "Split's B site choke limiting attacking compositions",
                "shelfLife": "weeks",
                "_rank": 1.0,
            },
        ],
    }))
    monkeypatch.setattr(collect_batches, "_audited_batch", accept_test_batch)
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch), "--out", str(out),
    ])

    assert collect_batches.main() == 0
    result = json.loads(out.read_text())
    assert [q["leadIn"] for q in result["quotes"]] == [
        "Split's B site choke limiting attacking compositions"
    ]


def test_cross_stream_shared_phrase_creates_visible_voice_hold(tmp_path, monkeypatch):
    first = tmp_path / "shanks.json"
    second = tmp_path / "som.json"
    out = tmp_path / "shared.json"
    shared = "I think Phoenix is the most fun agent to play"
    first.write_text(json.dumps({
        "streamer": "shanks_ttv",
        "quotes": [{
            "verbatimQuote": shared + ". You need to play this every game.",
            "leadIn": "Phoenix being the most fun agent",
            "shelfLife": "evergreen",
            "_rank": 2.0,
        }],
    }))
    second.write_text(json.dumps({
        "streamer": "tarik",
        "quotes": [{
            "verbatimQuote": shared + ". I think I'm going to dog again.",
            "leadIn": "Phoenix being the most fun agent",
            "shelfLife": "evergreen",
            "_rank": 1.0,
        }],
    }))
    monkeypatch.setattr(collect_batches, "_audited_batch", accept_test_batch)
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(first), str(second),
        "--out", str(out),
    ])

    assert collect_batches.main() == 0
    cards = json.loads(out.read_text())["quotes"]
    assert len(cards) == 1
    assert cards[0]["_streamer"] == "shanks_ttv"
    assert cards[0]["voiceUnverified"] is True
    warning = " ".join(cards[0].get("_warnings", [])).lower()
    assert "same words" in warning
    assert "tarik" in warning


def test_zero_ranked_junk_never_reaches_the_deck(tmp_path, monkeypatch):
    batch = tmp_path / "tenz.json"
    out = tmp_path / "deck.json"
    batch.write_text(json.dumps({
        "streamer": "tenz",
        "quotes": [{
            "verbatimQuote": (
                "Unfortunately that was my last one because I have to wake up "
                "really early tomorrow"
            ),
            "leadIn": "ending his stream early",
            "shelfLife": "evergreen",
            "_rank": 0.0,
        }],
    }))
    monkeypatch.setattr(collect_batches, "_audited_batch", accept_test_batch)
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch), "--out", str(out),
    ])

    assert collect_batches.main() == 0
    assert json.loads(out.read_text())["quotes"] == []


def test_s0m_only_keeps_competitive_or_game_state_analysis(tmp_path, monkeypatch):
    batch = tmp_path / "som.json"
    out = tmp_path / "deck.json"
    batch.write_text(json.dumps({
        "streamer": "s0mcs",
        "quotes": [
            {
                "verbatimQuote": (
                    "I think for Orion to stop raging on stream, he has to "
                    "start smoking and drinking a lot"
                ),
                "leadIn": "a humorous take on managing rage",
                "shelfLife": "evergreen",
                "_rank": 1.0,
            },
            {
                "verbatimQuote": (
                    "I thought all the noobs were in the morning. It is prime "
                    "time, people should be primed right now"
                ),
                "leadIn": "ranked skill by time of day",
                "shelfLife": "hours",
                "_rank": 1.0,
            },
            {
                "verbatimQuote": (
                    "Honestly, the new mouse, new mouse pad, and new PC make "
                    "me feel insane"
                ),
                "leadIn": "the impact of new gaming gear",
                "shelfLife": "evergreen",
                "_rank": 1.0,
            },
            {
                "verbatimQuote": (
                    "The VCT map pool gives defensive teams too much value on "
                    "Lotus because retakes are too predictable"
                ),
                "leadIn": "the VCT map pool favouring defense",
                "shelfLife": "weeks",
                "_rank": 1.0,
            },
        ],
    }))
    monkeypatch.setattr(collect_batches, "_audited_batch", accept_test_batch)
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch), "--out", str(out),
    ])

    assert collect_batches.main() == 0
    cards = json.loads(out.read_text())["quotes"]
    assert [card["leadIn"] for card in cards] == [
        "the VCT map pool favouring defense"
    ]


def test_fns_and_direct_vct_discussion_receive_final_deck_priority(
        tmp_path, monkeypatch):
    tenz = tmp_path / "tenz.json"
    fns = tmp_path / "fns.json"
    out = tmp_path / "deck.json"
    tenz.write_text(json.dumps({
        "streamer": "tenz",
        "quotes": [{
            "verbatimQuote": "Clove is a fun agent because the utility rewards aggression",
            "leadIn": "Clove rewarding aggressive play",
            "shelfLife": "weeks",
            "_rank": 1.0,
        }],
    }))
    fns.write_text(json.dumps({
        "streamer": "gofns",
        "quotes": [{
            "verbatimQuote": (
                "The VCT format gives teams too little time to adapt between "
                "series"
            ),
            "leadIn": "the VCT format limiting adaptation",
            "shelfLife": "weeks",
            "_rank": 1.0,
        }],
    }))
    monkeypatch.setattr(collect_batches, "_audited_batch", accept_test_batch)
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(tenz), str(fns), "--out", str(out),
    ])

    assert collect_batches.main() == 0
    cards = json.loads(out.read_text())["quotes"]
    assert [card["_streamer"] for card in cards] == ["gofns", "tenz"]


def test_model_lead_is_never_passed_into_production_evidence_scoring(
        tmp_path, monkeypatch):
    batch = tmp_path / "tenz.json"
    out = tmp_path / "deck.json"
    batch.write_text(json.dumps({
        "streamer": "tenz",
        "quotes": [{
            "verbatimQuote": "Clove rewards aggression when the utility is timed well",
            "leadIn": "VCT Champions grand final historical fact from August",
            "shelfLife": "weeks",
            "_rank": 1.0,
        }],
    }))
    seen: list[str] = []
    monkeypatch.setattr(collect_batches, "_audited_batch", accept_test_batch)
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    monkeypatch.setattr(
        collect_batches,
        "evidence_multiplier",
        lambda text: seen.append(text) or 1.0,
    )
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch), "--out", str(out),
    ])

    assert collect_batches.main() == 0
    assert seen == ["Clove rewards aggression when the utility is timed well"]


def test_posted_priority_source_cannot_suppress_unposted_duplicate(
        tmp_path, monkeypatch):
    fns = tmp_path / "fns.json"
    tenz = tmp_path / "tenz.json"
    out = tmp_path / "deck.json"
    shared = "The VCT format gives teams too little time to adapt between series"
    fns.write_text(json.dumps({
        "streamer": "gofns",
        "quotes": [{
            "verbatimQuote": shared,
            "leadIn": "the VCT format limiting adaptation",
            "shelfLife": "weeks",
            "_rank": 1.0,
        }],
    }))
    tenz.write_text(json.dumps({
        "streamer": "tenz",
        "quotes": [{
            "verbatimQuote": shared,
            "leadIn": "the VCT format limiting adaptation",
            "shelfLife": "weeks",
            "_rank": 1.0,
        }],
    }))

    def remove_posted_fns(cards):
        return (
            [card for card in cards if card.get("_streamer") != "gofns"],
            [card for card in cards if card.get("_streamer") == "gofns"],
        )

    monkeypatch.setattr(collect_batches, "_audited_batch", accept_test_batch)
    monkeypatch.setattr(collect_batches, "drop_posted", remove_posted_fns)
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(fns), str(tenz), "--out", str(out),
    ])

    assert collect_batches.main() == 0
    cards = json.loads(out.read_text())["quotes"]
    assert [card["_streamer"] for card in cards] == ["tenz"]


def test_s0m_career_statements_survive_but_transient_ranked_reactions_do_not():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "I don't think I will play professional VALORANT full time again",
    ) == ""
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs", "This agent is broken as shit",
    )
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs", "The Vandal feels so good today",
    )
    for ranked_chatter in (
        "We need more practice before ranked tonight",
        "TenZ made me miss that shot in ranked",
        "I think TenZ made me miss that shot on Split",
        "TenZ needs to practice on Jett",
        "TenZ needs to practice on Jett before VCT",
        "TenZ has to practice Jett before VCT",
        "TenZ should practice Jett on Split",
        "TenZ should practice his Jett on Split",
        "We should be practicing better on Jett",
        "TenZ is online. Practice is good in ranked",
        "I retired from pro play. TenZ needs to practice Jett before VCT",
        "Sentinels practice was great, and try practicing Jett before ranked",
        "Practice Jett before VCT because TenZ has a good routine",
        "TenZ needs to make this shot on Split",
        "TenZ needs to make that on Split",
        "TenZ should not miss that on Jett",
        "I need to make that on Split",
        "I think TenZ makes this shot on Jett before VCT",
        "I think TenZ made the shot at VCT Masters",
        "TenZ missed completely on that at VCT Masters",
        "I retired from pro play. TenZ made me miss that shot on Split",
        "Sentinels practice was great. TenZ made me miss that shot on Split",
        "TenZ should make more shots on Split",
        "TenZ needs to miss fewer shots on Split",
    ):
        assert collect_batches.s0m_ranked_rejection("s0mcs", ranked_chatter)

    for pro_take in (
        "I think zekken is the best duelist in North America",
        "Our practice quality this split was genuinely terrible",
        "We had terrible practice this split",
        "Sentinels practice has been terrible this split",
        "Sentinels practised poorly this split",
        "Sentinels practiced terribly this split",
        "TenZ practiced really well this month",
        "Our team practice has been much better this month",
        "I think TenZ can make it out of groups",
        "I think TenZ can make it out of groups this year",
        "TenZ will make-it-out-of-groups-this-year",
        "TenZ needs to make it out of groups because his shots are elite",
        "I think TenZ will miss the playoffs",
        "I retired because I was missing shots in pro play",
        "I think TenZ made more difficult shots than anyone at Masters",
        "TenZ should have made more shots than everyone at Masters",
        "TenZ had to make more shots than everyone at Masters",
        "TenZ missed every shot at Masters",
    ):
        assert collect_batches.s0m_ranked_rejection("s0mcs", pro_take) == ""


def test_s0m_keeps_named_pro_aggregate_shot_analysis_without_event_name():
    for pro_take in (
        "TenZ misses too many difficult shots because his positioning is poor",
        "TenZ made more difficult shots than anyone across the match",
    ):
        assert collect_batches.s0m_ranked_rejection("s0mcs", pro_take) == ""


def test_s0m_rejects_singular_adjective_modified_shot_reaction():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "I think TenZ made a difficult shot on Split",
    )


def test_s0m_keeps_durable_ambiguous_team_practice_recommendation():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "TenZ should practice with LOUD because their executes are weak",
    ) == ""


def test_s0m_rejects_bare_event_shot_action():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "At Masters, TenZ missed",
    )


def test_s0m_rejects_deictic_event_shot_reaction_with_adverb():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "At Masters, TenZ missed badly on that",
    )


def test_s0m_keeps_most_shots_as_aggregate_event_analysis():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "At Masters, TenZ missed most shots",
    ) == ""


def test_s0m_keeps_coordinated_aggregate_pro_shot_comparison():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "At Masters, TenZ made more shots and missed fewer shots than Aspas",
    ) == ""



def test_s0m_career_signal_cannot_rescue_conjoined_live_shot_chatter():
    for ranked_chatter in (
        "I retired from pro play and missed my shots on Split",
        "I retired from pro play and I missed my shots on Split",
        "I retired from pro play and then I missed my shots on Split",
        "I retired from pro play and somehow then I missed my shots on Split",
        "I retired from pro play and today in ranked I missed my shots on Split",
    ):
        assert collect_batches.s0m_ranked_rejection("s0mcs", ranked_chatter)


def test_s0m_bare_whiff_cannot_borrow_an_unrelated_career_signal():
    for ranked_chatter in (
        "I retired. TenZ whiffed",
        "I retired and TenZ whiffed",
    ):
        assert collect_batches.s0m_ranked_rejection("s0mcs", ranked_chatter)


def test_s0m_new_subject_clause_cannot_borrow_career_signal():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "I retired and TenZ peeked",
    )


def test_s0m_ranked_then_clause_cannot_borrow_event_signal():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "At Masters, TenZ made more difficult shots than Aspas, then in ranked he whiffed",
    )


def test_s0m_career_signal_does_not_rescue_same_clause_live_shot_chatter():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "After I retired from pro play I missed my shots on Split",
    )



def test_s0m_rejects_ephemeral_group_practice_assessment():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "Our practice was good tonight",
    )


def test_s0m_keeps_durable_named_team_practice_history():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "Sentinels practiced together every day this month before Champions",
    ) == ""


def test_s0m_practice_thoughts_must_each_be_substantive():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "My practice routine is before ranked and Sentinels practice has been terrible this split",
    )



def test_s0m_rejects_practice_command_after_introductory_comma():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "TenZ is good, practice Jett before ranked",
    )



def test_s0m_rejects_practice_command_after_named_addressee():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "Sentinels practice was terrible this split. TenZ, practice better before VCT",
    )



def test_s0m_rejects_unbounded_modal_practice_advice():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "TenZ needs to spend a lot more time in better practice before VCT",
    )


def test_s0m_review_regressions_distinguish_ranked_chatter_from_pro_analysis():
    rejected = (
        "I think I should practice my Jett more",
        "I think TenZ makes that shot on Split",
        "I think TenZ hit that shot on Split",
        "This isn't pro play; I need to practice on Jett",
        "My practice routine is before ranked",
        "I have practice sessions after ranked",
        "My practice schedule is busy",
    )
    accepted = (
        "The team's practice has been worse this year",
        "At VCT Masters, TenZ missed too many shots because his positioning was poor",
        "TenZ should practice with Sentinels because their executes are weak",
        "I think I should go pro again",
        "TenZ can make difficult shots consistently in VCT",
    )
    mismatches = {
        text: collect_batches.s0m_ranked_rejection("s0mcs", text)
        for text in rejected
        if not collect_batches.s0m_ranked_rejection("s0mcs", text)
    }
    mismatches.update({
        text: collect_batches.s0m_ranked_rejection("s0mcs", text)
        for text in accepted
        if collect_batches.s0m_ranked_rejection("s0mcs", text)
    })
    assert mismatches == {}


def test_practice_still_gets_global_pro_scene_priority_for_other_sources():
    assert collect_batches.final_priority_multiplier(
        "tenz", "Our practice quality this split was genuinely terrible",
    ) == collect_batches.PRO_SCENE_PRIORITY_BONUS


def test_names_someone_matches_bundled_multiword_team_names_and_aliases():
    for team_name in ("Karmine Corp", "KCorp", "KC Corp"):
        assert collect_batches.names_someone(team_name)


def test_ordinary_adjective_team_form_needs_identity_context():
    assert not collect_batches.names_someone("this is better when it is loud")


def test_ordinary_verb_team_form_needs_identity_context():
    assert not collect_batches.names_someone("I envy their better setup")


def test_ordinary_team_nouns_do_not_become_identities_via_comparison_grammar():
    for generic_text in (
        "envy is worse than jealousy",
        "loud is better than quiet for alarms",
    ):
        assert not collect_batches.names_someone(generic_text), generic_text


def test_styled_ambiguous_team_words_still_need_identity_grammar():
    for generic_text in (
        "This is LOUD",
        "LOUD alarms are better than quiet alarms",
        "I ENVY their setup",
        "MADE IN BRAZIL products are better",
        "PACIFIC ESPORTS keeps growing",
        "LOUD is better than quiet for alarms",
    ):
        assert not collect_batches.names_someone(generic_text), generic_text


def test_ambiguous_team_occurrence_cannot_borrow_unrelated_competitive_context():
    for text in (
        "Loud is better than quiet for alarms. The match went overtime.",
        "Envy is worse than jealousy. The series lasted five maps.",
    ):
        assert not collect_batches.names_someone(text), text


def test_generic_occurrence_does_not_veto_later_genuine_occurrence():
    assert collect_batches.names_someone(
        "The loud alarm stopped. LOUD qualified for Masters."
    )


def test_word_shaped_multiword_team_aliases_need_identity_context():
    for generic_text in (
        "This mouse was made in Brazil",
        "Pacific esports keeps growing",
    ):
        assert not collect_batches.names_someone(generic_text), generic_text


def test_ordinary_word_team_form_keeps_explicit_subject_grammar():
    for team_text in (
        "LOUD is better than everyone",
        "LOUD better than everyone",
    ):
        assert collect_batches.names_someone(team_text)


def test_ambiguous_team_forms_keep_explicit_object_grammar():
    for team_text in (
        "Envy is better than LOUD",
        "LOUD is better than Envy",
    ):
        assert collect_batches.names_someone(team_text), team_text


def test_kru_team_aliases_remain_named_identities():
    for team_text in (
        "KRÜ qualified for Masters",
        "KRÜ Esports won the match",
    ):
        assert collect_batches.names_someone(team_text), team_text


def test_other_obvious_bundled_team_words_need_identity_context():
    for generic_text in (
        "their secret is safe",
        "this trace is faint",
        "our mates arrived",
        "the wolves howled",
        "the giants slept",
        "the heretics existed",
        "fur keeps us warm",
        "vitality matters",
        "zeta is a Greek letter",
        "all gamers need practice",
        "next gen hardware",
        "that makes full sense",
        "global esports keeps growing",
        "a leviathan lives in the ocean",
        "the liquid spilled",
    ):
        assert not collect_batches.names_someone(generic_text), generic_text


def test_ordinary_team_forms_keep_explicit_competitive_subject_grammar():
    for team_text in (
        "Envy qualified for Masters",
        "Wolves won the map",
        "Secret beat them 2-0",
        "Trace signed a new player",
        "Giants lost the series",
        "Heretics qualified for Champions",
        "FUR beat them on Lotus",
        "ZETA won at Masters",
        "All Gamers won the map",
        "GEN signed a new player",
        "FULL SENSE won the map",
        "Global Esports signed a player",
        "Sentinels won the match",
        "Leviathan lost the series",
    ):
        assert collect_batches.names_someone(team_text), team_text



def test_s0m_keeps_word_handle_aggregate_analysis_in_clear_name_context():
    assert collect_batches.s0m_ranked_rejection(
        "s0mcs",
        "At Masters, leaf missed every shot",
    ) == ""


def test_s0m_keeps_word_handle_with_natural_subject_modifiers():
    for pro_take in (
        "At Masters, leaf was missing every shot throughout the event",
        "At Masters, leaf consistently missed every shot",
        "At Masters, leaf has missed too many shots because his positioning is poor",
    ):
        assert collect_batches.s0m_ranked_rejection("s0mcs", pro_take) == ""


def test_word_handle_action_requires_competitive_context(tmp_path, monkeypatch):
    import editorial

    generic_prose = "Autumn made everything better"
    monkeypatch.setattr(editorial, "CONFIG_DIR", tmp_path)
    editorial.load_roster.cache_clear()
    collect_batches._known_names.cache_clear()
    collect_batches._ambiguous_names.cache_clear()
    try:
        assert not collect_batches.names_someone(generic_prose)
        assert collect_batches.s0m_ranked_rejection("s0mcs", generic_prose)
    finally:
        editorial.load_roster.cache_clear()
        collect_batches._known_names.cache_clear()
        collect_batches._ambiguous_names.cache_clear()


def test_ordinary_word_alias_needs_identity_context(monkeypatch):
    import editorial

    monkeypatch.setattr(
        editorial,
        "load_roster",
        lambda: {
            "players": [
                {
                    "handle": "VerifiedPro",
                    "aliases": ["table"],
                    "verified": True,
                    "role": "player",
                },
            ],
            "teams": {},
        },
    )
    collect_batches._known_names.cache_clear()
    collect_batches._ambiguous_names.cache_clear()
    try:
        assert not collect_batches.names_someone("put it on the table")
    finally:
        collect_batches._known_names.cache_clear()
        collect_batches._ambiguous_names.cache_clear()


def test_names_someone_fails_closed_when_ambiguous_name_derivation_fails(monkeypatch):
    import editorial

    class BrokenWordHandles:
        def __iter__(self):
            raise RuntimeError("dictionary unavailable")

    monkeypatch.setattr(editorial, "HANDLES_THAT_ARE_WORDS", BrokenWordHandles())
    collect_batches._ambiguous_names.cache_clear()
    try:
        assert not collect_batches.names_someone("Split")
        assert not collect_batches.names_someone("TenZ")
    finally:
        collect_batches._ambiguous_names.cache_clear()



def test_known_names_skips_malformed_configured_roster_entries(monkeypatch):
    import editorial

    monkeypatch.setattr(
        editorial,
        "load_roster",
        lambda: {
            "players": [None, {"handle": 7, "aliases": "not-a-list"}],
            "teams": {"BAD": None},
        },
    )
    collect_batches._known_names.cache_clear()
    try:
        assert "tenz" in collect_batches._known_names()
        assert "karmine corp" in collect_batches._known_names()
    finally:
        collect_batches._known_names.cache_clear()



def test_known_names_excludes_explicitly_unverified_roster_entries(monkeypatch):
    import editorial

    monkeypatch.setattr(
        editorial,
        "load_roster",
        lambda: {
            "players": [
                {"handle": "BogusPro", "verified": False, "role": "player"},
                {"handle": "MissingTrust", "role": "player"},
                {"handle": "VerifiedPro", "verified": True, "role": "player"},
            ],
            "teams": {
                "BAD": {"name": "Fake Team", "verified": False},
                "MISSING": {"name": "Unmarked Team"},
                "OK": {"name": "Verified Team", "verified": True},
            },
        },
    )
    collect_batches._known_names.cache_clear()
    try:
        names = collect_batches._known_names()
        assert "boguspro" not in names
        assert "missingtrust" not in names
        assert "bad" not in names
        assert "fake team" not in names
        assert "missing" not in names
        assert "unmarked team" not in names
        assert "verifiedpro" in names
        assert "ok" in names
        assert "verified team" in names
    finally:
        collect_batches._known_names.cache_clear()



def test_known_names_excludes_explicit_non_player_roles(monkeypatch):
    import editorial

    monkeypatch.setattr(
        editorial,
        "load_roster",
        lambda: {
            "players": [
                {"handle": "CoachOnly", "verified": True, "role": "head coach"},
                {"handle": "ValidSub", "verified": True, "role": "sub"},
            ],
            "teams": {},
        },
    )
    collect_batches._known_names.cache_clear()
    try:
        names = collect_batches._known_names()
        assert "coachonly" not in names
        assert "validsub" in names
    finally:
        collect_batches._known_names.cache_clear()



def test_s0m_team_practice_analysis_uses_bundled_runtime_roster(tmp_path, monkeypatch):
    import editorial

    monkeypatch.setattr(editorial, "CONFIG_DIR", tmp_path)
    editorial.load_roster.cache_clear()
    collect_batches._known_names.cache_clear()
    collect_batches._ambiguous_names.cache_clear()
    try:
        assert collect_batches.names_someone("Sentinels")
        assert collect_batches.s0m_ranked_rejection(
            "s0mcs",
            "TenZ should practice with Sentinels because their executes are weak",
        ) == ""
    finally:
        editorial.load_roster.cache_clear()
        collect_batches._known_names.cache_clear()
        collect_batches._ambiguous_names.cache_clear()


def test_vct_preference_runs_after_the_per_streamer_cap(tmp_path, monkeypatch):
    batch = tmp_path / "tenz.json"
    out = tmp_path / "deck.json"
    generic = "I think Asuna is better than most duelists right now"
    batch.write_text(json.dumps({
        "streamer": "tenz",
        "quotes": [
            {
                "verbatimQuote": generic,
                "leadIn": "Asuna's level",
                "shelfLife": "weeks",
                "_rank": 1.0,
            },
            {
                "verbatimQuote": "The VCT Masters playoffs need a better map pool",
                "leadIn": "the VCT map pool",
                "shelfLife": "weeks",
                "_rank": 0.96,
            },
        ],
    }))
    monkeypatch.setattr(collect_batches, "_audited_batch", accept_test_batch)
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    monkeypatch.setattr(collect_batches, "evidence_multiplier", lambda _text: 1.0)
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch), "--out", str(out),
        "--per-streamer", "1",
    ])

    assert collect_batches.main() == 0
    cards = json.loads(out.read_text())["quotes"]
    assert [card["verbatimQuote"] for card in cards] == [generic]


def test_s0m_source_policy_runs_only_after_batch_audit(
        tmp_path, monkeypatch):
    quote = "VCT Masters teams need deeper map pools to survive playoffs"
    batch = tmp_path / "s0m.json"
    batch.write_text(json.dumps({
        "streamer": "s0mcs",
        "quotes": [{
            "verbatimQuote": quote,
            "leadIn": "VCT Masters map pools",
            "shelfLife": "weeks",
            "_rank": 1.0,
        }],
    }))

    events = []

    def audited_first(path):
        events.append("audit")
        return accept_test_batch(path)

    def track_source_policy(_streamer, _text):
        events.append("policy")
        return ""

    monkeypatch.setattr(collect_batches, "_audited_batch", audited_first)
    monkeypatch.setattr(collect_batches, "s0m_ranked_rejection",
                        track_source_policy)
    monkeypatch.setattr(collect_batches, "drop_posted",
                        lambda quotes: (quotes, []))
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch), "--out", str(tmp_path / "out.json"),
    ])

    assert collect_batches.main() == 0
    assert events[:2] == ["audit", "policy"]


# George, 27 September 2026: "i want you to weigh fns' voice higher than anybody elses ... everybody else is
# good to keep, so we just end up with more quotes". The weighting must ADD room, never take it.
def test_a_weighted_speaker_gets_a_bigger_cap_and_nobody_else_shrinks():
    from collect_batches import cap_per_streamer
    quotes = ([{"_streamer": "gofns", "verbatimQuote": f"fns take {i}"} for i in range(9)]
              + [{"_streamer": "sliggytv", "verbatimQuote": f"sliggy take {i}"} for i in range(9)])
    kept, dropped = cap_per_streamer(quotes, 6, {"gofns": 1.5})
    counts = {}
    for q in kept:
        counts[q["_streamer"]] = counts.get(q["_streamer"], 0) + 1
    assert counts["gofns"] == 9        # 6 * 1.5
    assert counts["sliggytv"] == 6     # untouched
    # the weighting adds room for FNS; it never drops one of his
    assert not [d for d in dropped if d.startswith("gofns")]


def test_the_weight_table_is_read_from_the_config():
    from config import Config, parse_speaker_weights
    weights = parse_speaker_weights(Config().speaker_weights)
    assert weights.get("gofns", 0) > 1.0, "FNS should be weighted by default"


def test_an_unweighted_speaker_is_exactly_as_before():
    from pipeline import speaker_weight
    from config import Config
    assert speaker_weight(Config(), "sliggytv") == 1.0


def test_long_cards_are_not_sunk_below_the_blue_verified_length():
    """14 Nov 2026: 38 of George's 44 quote posts ran over 280 characters (he is
    Blue-verified). Only a card longer than anything he posts goes to the end."""
    import collect_batches as cb
    a = {"tweetDraft": "x" * 400, "_score": 2.0}
    b = {"tweetDraft": "x" * 120, "_score": 1.0}
    huge = {"tweetDraft": "x" * 900, "_score": 9.0}
    out = cb.apply_final_priority([b, huge, a])
    assert out == [a, b, huge]
