"""What a card is ABOUT decides whose face goes on it.

Read the lead-in wrong and the card carries the wrong team's player — a
mistake no verbatim check can catch, because the quote is still perfect. These
cases are taken from real lead-ins in the shipped batch.
"""

from __future__ import annotations

import json
import sys

import pytest

import enrich_cards
from enrich_cards import about_team, speaker_handle, strip_emoji, team_names
from image_roster import load_merged

ROSTER, _ = load_merged()
FORMS = team_names(ROSTER)


def subject(lead_in: str) -> str:
    return about_team(lead_in, "", ROSTER, FORMS)


@pytest.mark.parametrize("lead_in,expected", [
    ("KC 🇫🇷's turnaround from 0-5 to grand finals", "Karmine Corp"),
    ("Leviathan 🇦🇷's championship prospects", "LEVIATÁN"),
    ("PRX 🇸🇬 recurring problem costing them finals", "Paper Rex"),
    ("G2 🇺🇸's consistency in Americas competition", "G2 Esports"),
    ("Sentinels 🇺🇸' expectations given their resources", "Sentinels"),
    ("the narrative around G2 🇺🇸's 2025 season dominance", "G2 Esports"),
])
def test_team_in_the_lead_in_is_the_subject(lead_in, expected):
    assert subject(lead_in) == expected


def test_longest_team_form_wins():
    """'Team Liquid' must not be read as some other team containing 'Liquid'."""
    assert subject("Liquid 🇳🇱 being Nats's team, not Team Liquid 🇳🇱") == "Team Liquid"


@pytest.mark.parametrize("lead_in", [
    "Turkish teams always having weak links",
    "Abyss in the competitive map pool",
    "pistol rounds determining map outcomes",
    "Cypher's inability to solo anchor against Yoru",
    "money not buying love",
    "his favorite opponent to face",
    "why he can't make an EU team",
    "the disparity in esports roster decisions",
    "expectations playing with strong teammates",
])
def test_no_team_means_two_photos_of_the_speaker(lead_in):
    """A card about nobody in particular gets a second speaker photo.

    Returning a spurious team here is the expensive failure: it puts an
    unrelated player's face on a card about the map pool.
    """
    assert subject(lead_in) == ""


@pytest.mark.parametrize("lead_in", [
    "the guts of a comeback",          # 'TS' inside 'guts'
    "his best efforts this season",    # 'EF' inside 'efforts'
    "George's read on the meta",       # 'GE' inside 'George'
    "the genius of that play",         # 'GE' inside 'genius'
])
def test_short_codes_do_not_match_inside_words(lead_in):
    """Two-letter codes are only teams as their own capitalised word."""
    assert subject(lead_in) == ""


def test_emoji_are_stripped_before_matching():
    assert strip_emoji("KC 🇫🇷's turnaround") == "KC's turnaround"


def test_speaker_is_read_from_the_card_header():
    card = {"tweetDraft": '🎙️ FNS 🇨🇦 on the map pool:\n\n"Words."',
            "_streamer": "fns"}
    assert speaker_handle(card) == "FNS"


def test_speaker_handle_is_canonicalised():
    """The desk writes 'sliggytv'; the photo roster knows him as 'Sliggy'."""
    card = {"tweetDraft": "", "_streamer": "sliggytv"}
    assert speaker_handle(card) == "Sliggy"


def test_verified_name_casing_never_rewrites_quoted_words(monkeypatch):
    card = {
        "leadIn": "ardiis on the roster",
        "verbatimQuote": "ardiis belongs on the roster",
        "tweetDraft": (
            '🎙️ tester on ardiis on the roster:\n\n'
            '"ardiis belongs on the roster"'
        ),
    }

    class Verifier:
        index = {"source": "test"}

        @staticmethod
        def resolve(name):
            return {
                "verified": True,
                "canonical": "Ardiis",
                "basis": "test",
                "url": "https://example.invalid/player",
            }

    monkeypatch.setattr(
        enrich_cards, "named_player_handles", lambda text: ["ardiis"]
    )

    enrich_cards.verify_card_player_names(
        card, Verifier(), speaker="tester", roster={}
    )

    assert card["leadIn"] == "Ardiis on the roster"
    assert "Ardiis on the roster" in card["tweetDraft"].split("\n\n", 1)[0]
    assert card["verbatimQuote"] == "ardiis belongs on the roster"
    assert '"ardiis belongs on the roster"' in card["tweetDraft"]


def test_name_repairs_are_scoped_to_the_draft_header():
    draft = (
        '🎙️ tester on Leviathan\'s chances:\n\n'
        '"Leviathan can win this event."'
    )
    repair = getattr(enrich_cards, "repair_draft_header", enrich_cards.repair_names)

    repaired, _changes = repair(draft)

    header, quoted = repaired.split("\n\n", 1)
    assert "Leviatán" in header
    assert quoted == '"Leviathan can win this event."'


def test_team_casing_is_scoped_to_the_draft_header():
    draft = '🎙️ tester on Lev\'s chances:\n\n"Lev can win this event."'
    repair = getattr(
        enrich_cards, "fix_draft_header_team_casing", enrich_cards.fix_team_casing
    )

    repaired, _changes = repair(draft)

    header, quoted = repaired.split("\n\n", 1)
    assert "LEV" in header
    assert quoted == '"Lev can win this event."'


def test_resume_still_populates_final_audit_metadata(monkeypatch, tmp_path):
    batch = tmp_path / "batch.json"
    out = tmp_path / "out.json"
    batch.write_text(json.dumps({
        "streamer": "tester",
        "quotes": [{
            "imagesComplete": True,
            "leadIn": "the match",
            "verbatimQuote": "we are definitely winning",
            "tweetDraft": '🎙️ tester on the match:\n\n"we are definitely winning"',
            "closer": "",
            "startSeconds": 1.0,
            "endSeconds": 2.0,
            "vodUrl": "https://example.invalid/videos/1",
            "speakerConfidence": 1.0,
            "speakerBasis": "stream owner",
        }],
    }), encoding="utf-8")

    class Verifier:
        index = {}

        def __init__(self, *args, **kwargs):
            pass

        def resolve(self, name):
            raise AssertionError(f"unexpected player lookup: {name}")

    monkeypatch.setattr(enrich_cards, "load_merged", lambda: ({}, {}))
    monkeypatch.setattr(enrich_cards, "load_or_refresh", lambda *a, **k: {})
    monkeypatch.setattr(enrich_cards, "LiquipediaNameVerifier", Verifier)
    monkeypatch.setattr(
        enrich_cards, "credit_line", lambda *a, **k: "[tester Stream, Sep 9]")
    monkeypatch.setattr(
        enrich_cards, "restore_speaker_flag", lambda draft, *a, **k: (draft, None))
    monkeypatch.setattr(
        sys, "argv",
        ["enrich_cards.py", str(batch), "--out", str(out),
         "--resume", "--no-images"],
    )

    assert enrich_cards.main() == 0
    card = json.loads(out.read_text(encoding="utf-8"))["quotes"][0]
    assert card["streamCredit"] == "[tester Stream, Sep 9]"
    assert card["tweetDraft"].endswith("[tester Stream, Sep 9]")
