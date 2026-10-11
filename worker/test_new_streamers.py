"""The streamers added on 2 Sep, and what each one needed.

Adding a creator touches three places, and missing any one of them produces a
card that looks fine and is wrong:

  * the DB (`streamers`) — otherwise the watcher never polls them
  * roster_supplement.json — otherwise no flag and no photos
  * image_roster's region + alias tables — otherwise the Flickr search fans
    out across all four accounts, and the byline prints a Twitch login

The nationality rule is unchanged and is why every entry here carries a
`source`: researched individually and cited, never inferred from a team's
region. That rule exists because a vlr.gg CSS bug once made an entire roster
read as American.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from enrich_cards import _speaker_is_player
from image_roster import (
    HANDLE_ALIASES,
    STREAMER_REGIONS,
    canonical_handle,
    merge_desk_roster,
)

REPO = Path(__file__).resolve().parent.parent
DB = REPO / "data" / "desk.db"
SUPPLEMENT = Path(__file__).parent / "roster_supplement.json"

ADDED = ["mixwell", "tck10", "shahzam", "sacy"]


@pytest.fixture(scope="module")
def supplement():
    return json.loads(SUPPLEMENT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def merged():
    people = merge_desk_roster({"players": []})["players"]
    return {p["handle"].lower(): p for p in people}


@pytest.mark.parametrize("handle,expected", [
    ("ardiis", True),
    ("sacy", True),
    ("shahzam", True),
    ("tenz", True),
    ("sliggy", False),
    ("tarik", False),
])
def test_image_roster_preserves_speaker_player_roles(handle, expected, merged):
    roster = {"players": list(merged.values())}
    assert _speaker_is_player(handle, roster) is expected


@pytest.mark.parametrize("login", ADDED)
def test_each_is_present_in_the_streamers_table(login):
    """A streamer absent from the DB is never checked, however good they are.

    Presence, not activity. The non-English three (mixwell, tck10, sacy) were
    later deactivated — the editor cannot fact-check a Spanish or Portuguese
    quote, so their cards could never ship. Their rows stay so the plumbing
    tested below (roster entry, flag, region, alias) is still exercised and
    reactivating them is a one-line change.

    See test_roster_focus.py for the active-roster policy.
    """
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    row = con.execute("select active, priority from streamers where twitch_login = ?",
                      (login,)).fetchone()
    con.close()
    assert row, f"{login} is not in the streamers table"


def test_the_english_speakers_among_them_are_still_active():
    """shahzam and tenz were the point of that batch. They stay on."""
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        for login in ("shahzam", "tenz"):
            row = con.execute(
                "select active from streamers where twitch_login = ?",
                (login,)).fetchone()
            assert row and row[0] == 1, f"{login} is inactive"
    finally:
        con.close()


@pytest.mark.parametrize("handle", ["mixwell", "tck", "shahzam", "sacy"])
def test_each_has_a_verified_flag_with_a_citation(handle, merged):
    """No flag ships unless someone checked it and wrote down where."""
    person = merged.get(handle)
    assert person, f"{handle} did not reach the image roster"
    assert person.get("flag"), f"{handle} has no flag"
    assert person.get("flag_verified") is True


@pytest.mark.parametrize("handle,flag", [
    ("mixwell", "🇪🇸"),
    ("tck", "🇧🇷"),
    ("shahzam", "🇺🇸"),
    ("sacy", "🇧🇷"),
])
def test_the_flags_match_the_research(handle, flag, merged):
    assert merged[handle]["flag"] == flag


def test_shahzam_is_flagged_by_nationality_not_heritage(supplement):
    """American, of Pakistani descent — the same call already made for tarik."""
    entry = next(p for p in supplement["players"] if p["handle"] == "ShahZaM")
    assert entry["flag"] == "🇺🇸"
    assert "descent" in entry["source"], "the reasoning must be recorded"


@pytest.mark.parametrize("handle,region", [
    ("mixwell", "emea"),      # EMEA coverage is the reason he was added
    ("tck", "americas"),
    ("shahzam", "americas"),
    ("sacy", "americas"),
])
def test_photo_search_goes_to_the_right_account(handle, region, merged):
    """A missing region searches all four accounts for a worse answer."""
    assert STREAMER_REGIONS[handle] == region
    assert merged[handle]["region"] == region


def test_the_tck_login_maps_to_the_roster_handle():
    """The Twitch login is tck10; the roster and the byline say TcK."""
    assert canonical_handle("tck10") == "TcK"


@pytest.mark.parametrize("login,shown", [
    ("shahzam", "ShahZaM"),
    ("sacy", "Sacy"),
    ("tenz", "TenZ"),
    ("tck10", "TcK"),
    ("gofns", "FNS"),
])
def test_bylines_use_the_name_they_are_known_by(login, shown):
    """Logins are lowercase; "🎙️ shahzam" is not how the card should read."""
    assert canonical_handle(login) == shown


def test_every_supplement_entry_cites_a_source(supplement):
    """The rule that survived the vlr.gg CSS bug."""
    for person in supplement["players"]:
        if person.get("flag_verified"):
            assert person.get("source"), f"{person['handle']} has a flag but no source"


def test_aliases_cover_the_spellings_a_transcript_will_produce(merged):
    for handle, expected in [("tck", "tck10"), ("mixwell", "Mixwell"),
                             ("shahzam", "shahzam"), ("sacy", "SACY")]:
        assert expected in merged[handle]["aliases"], \
            f"{handle} is missing the alias {expected!r}"


def test_no_alias_collides_with_another_persons_handle(merged):
    """An alias that matches someone else's handle misattributes photos."""
    handles = set(merged)
    for handle, person in merged.items():
        for alias in person.get("aliases", []):
            if alias.lower() in handles and alias.lower() != handle:
                pytest.fail(f"{handle}'s alias {alias!r} is also a handle")


def test_the_refreshed_competitive_roster_fills_the_image_rosters_squads(tmp_path, monkeypatch):
    """The shipped image asset lists the twelve Chinese orgs with nobody under them, so
    a team photo could not be accepted for JDG, EDG or TYLOO — a team frame is only
    taken when the caption names somebody on that squad. Six JDG cards and three EDG
    cards shipped with no team photo on George's deck of 28 September 2026.
    """
    import editorial
    import image_roster

    config = tmp_path / "config"
    config.mkdir()
    (config / "roster.json").write_text(json.dumps({"teams": {}, "players": [
        {"handle": "jkuro", "real_name": "Ju Kuro", "team": "JDG", "region": "china",
         "flag": "🇨🇳", "flag_verified": True, "verified": True, "aliases": ["jukuro"]},
        # Already in the asset under an old team: the refreshed team wins, the asset's
        # own spelling of the real name does not change.
        {"handle": "TenZ", "real_name": "WRONG SPELLING", "team": "SEN", "aliases": ["tenzy"]},
    ]}), encoding="utf-8")
    monkeypatch.setattr(editorial, "CONFIG_DIR", config)

    merged = image_roster.merge_desk_roster({"teams": {}, "players": [
        {"handle": "TenZ", "real_name": "Tyson Ngo", "team": "", "aliases": ["tenzy"]},
    ]})
    people = {p["handle"]: p for p in merged["players"]}
    assert people["jkuro"]["team"] == "JDG"
    assert people["TenZ"]["team"] == "SEN"
    assert people["TenZ"]["real_name"] == "Tyson Ngo"


def test_a_missing_competitive_roster_does_not_break_the_image_roster(tmp_path, monkeypatch):
    import editorial
    import image_roster

    monkeypatch.setattr(editorial, "CONFIG_DIR", tmp_path / "nothing-here")
    merged = image_roster.merge_desk_roster({"teams": {}, "players": [{"handle": "TenZ"}]})
    assert [p["handle"] for p in merged["players"]][0] == "TenZ"
