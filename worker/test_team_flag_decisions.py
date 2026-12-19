"""George, 19 Dec 2026: FNATIC and Team Liquid carry 🇪🇺 on cards.

roster.json said 🇪🇺 all along, but the supplement's cited 🇬🇧 and 🇳🇱 were laid over it, so the
18-19 Dec decks read "FNATIC 🇬🇧" and "Team Liquid 🇳🇱". A decided flag now beats the supplement,
and a card cut before the decision shows the decided flag on the deck.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

WORKER = Path(__file__).resolve().parent
REPO = WORKER.parent
sys.path.insert(0, str(WORKER))


@pytest.fixture()
def ed(monkeypatch):
    monkeypatch.setenv("EDITORIAL_CONFIG_DIR", str(REPO / "config" / "editorial"))
    import importlib
    import editorial
    editorial = importlib.reload(editorial)
    editorial.load_roster.cache_clear()
    yield editorial
    editorial.load_roster.cache_clear()


def test_the_repo_files_agree_on_the_decided_flags():
    roster = json.loads((REPO / "config" / "editorial" / "roster.json").read_text(encoding="utf-8"))
    supplement = json.loads((WORKER / "roster_supplement.json").read_text(encoding="utf-8"))
    for code in ("FNC", "TL"):
        assert roster["teams"][code]["flag"] == "🇪🇺" and roster["teams"][code]["flag_decided"]
        assert supplement["teams"][code]["flag"] == "🇪🇺"


def test_a_decided_flag_beats_the_supplement(ed):
    base = {"teams": {"TL": {"name": "Team Liquid", "flag": "🇪🇺", "verified": True,
                             "flag_decided": "George, 19 Dec 2026"},
                      "KC": {"name": "Karmine Corp", "flag": "🇪🇺", "verified": True}}}
    extra = {"teams": {"TL": {"flag": "🇳🇱", "flag_verified": True},
                       "KC": {"flag": "🇫🇷", "flag_verified": True}}}
    out = ed.merge_team_flags(base, extra)
    assert out["teams"]["TL"]["flag"] == "🇪🇺"          # the decision stands
    assert out["teams"]["KC"]["flag"] == "🇫🇷"          # a placeholder is still corrected


@pytest.mark.parametrize("name", ["FNATIC", "Team Liquid", "Liquid"])
def test_a_card_naming_fnatic_or_liquid_renders_the_eu_flag(ed, name):
    body, _, _ = ed.annotate_quote_teams(f"Honestly I think {name} are going to be really good next year")
    assert f"{name} 🇪🇺" in body


def test_other_team_flags_are_unchanged(ed):
    for name, flag in (("KC", "🇫🇷"), ("Team Heretics", "🇪🇸"), ("G2", "🇺🇸"), ("Team Vitality", "🇫🇷"),
                       ("NAVI", "🇺🇦"), ("GIANTX", "🇬🇧"), ("LEV", "🇦🇷")):
        assert ed.team_flag(name) == flag, name


def test_an_older_card_shows_the_decided_flag_on_the_deck(ed):
    import render_deck
    text = ("🎙️ FNC Boaster 🇬🇧 on the new roster:\n\n\"FNATIC 🇬🇧 look scary, and Team Liquid 🇳🇱 are "
            "nowhere. KC 🇫🇷 will be fine.\"")
    (card,) = render_deck._payload([{"tweetDraft": text, "images": []}])
    assert "FNATIC 🇪🇺" in card["text"] and "Team Liquid 🇪🇺" in card["text"]
    assert "Boaster 🇬🇧" in card["text"] and "KC 🇫🇷" in card["text"]   # a player's own flag stays
