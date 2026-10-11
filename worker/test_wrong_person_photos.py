"""22 September deck: two cards carried the wrong person.

- "Autumn's level for Global Esports" got "Coach autumn of EDward Gaming" — same handle, a coach of another
  team. Autumn of GE is a player.
- "TYLOO's strengths under Suphat" got "Coach alecks of Paper Rex (L) speaks with esports caster Sideshow",
  counted as a solo photo of Sideshow, and no photo of SiuFatBB at all because "Suphat" matched nobody.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_images.captions import caption_role_conflicts, is_solo, names_several_people  # noqa: E402
from enrich_cards import about_person  # noqa: E402

AUTUMN = {"handle": "Autumn", "real_name": "Kale Dunne", "role": "player", "team": "GE"}
SIDESHOW = {"handle": "Sideshow", "real_name": "Josh Wilkinson", "role": "analyst / caster", "team": ""}


def _photo(caption, tags=""):
    return {"id": "1", "title": "", "tags": tags, "description": {"_content": caption}}


def test_a_coach_with_the_same_handle_is_not_the_player():
    edg = _photo("Coach autumn of EDward Gaming speaks during press conference at the VALORANT Masters London "
                 "held at the Copper Box Arena on June 20, 2026 in London, England (Photo by Liu/Riot Games)",
                 "edwardgaming autumn")
    assert caption_role_conflicts(edg, AUTUMN)
    ge = _photo("Autumn of Global Esports competes at VALORANT Masters London on June 12, 2026 (Photo by X/Riot Games)")
    assert not caption_role_conflicts(ge, AUTUMN)


def test_a_caster_is_still_allowed_on_a_casters_card():
    shot = _photo('TOKYO, JAPAN - JUNE 21: Esports caster Josh "Sideshow" Wilkinson is seen at VALORANT Masters Tokyo '
                  'Brackets Stage on June 21, 2023 in Tokyo, Japan.')
    assert not caption_role_conflicts(shot, SIDESHOW)
    assert is_solo(shot, SIDESHOW)


def test_speaks_with_is_two_people():
    two = ('TOKYO, JAPAN - JUNE 17: Coach Alexandre "alecks" Salle of Paper Rex (L) speaks with esports caster '
           'Josh "Sideshow" Wilkinson upon arrival at VALORANT Masters Tokyo Brackets Stage on June 17, 2023.')
    assert names_several_people(two)
    assert not is_solo(_photo(two, "paperrex"), SIDESHOW)


def test_with_the_trophy_is_still_one_person():
    one = ('CHIBA, JAPAN - JUNE 25: Leo "Leo" Jannesson of Fnatic poses with the VALORANT Masters Tokyo Grand Finals '
           'Trophy after victory at Makuhari Messe on June 25, 2023.')
    assert not names_several_people(one)


def test_an_alias_finds_the_player_the_transcript_misspelled():
    roster = {"players": [
        {"handle": "SiuFatBB", "role": "player", "team": "TYL", "aliases": ["Suphat", "Siu Fat", "SiuFat"]},
        {"handle": "alecks", "role": "coach", "team": "PRX", "aliases": ["alecs", "aleks", "alex"]},
    ]}
    assert about_person("TYLOO's strengths under Suphat", roster) == "SiuFatBB"
    assert about_person("alex on the new patch", roster) == "", "short aliases still do not match"


TEAMS = {"GE": {"name": "Global Esports", "aliases": ["Global Esports"]},
         "EDG": {"name": "EDward Gaming", "aliases": ["EDG", "Edward Gaming"]}}


def test_the_same_handle_on_another_team_is_not_him():
    from hermes_images.captions import caption_team_conflicts
    # No "Coach" in this one: only the team tells them apart, and it is newer than GE's photos.
    edg = _photo("autumn of EDward Gaming walks on stage at the VALORANT Masters London held at the Copper Box Arena "
                 "on June 19, 2026 in London, England (Photo by Colin Young-Wolff/Riot Games)", "autumn")
    assert caption_team_conflicts(edg, AUTUMN, TEAMS)
    ge = _photo("autumn of Global Esports competes onstage at the VALORANT Masters London held at the Copper Box Arena "
                "on June 10, 2026 in London, England (Photo by Colin Young-Wolff/Riot Games)", "globalesports autumn")
    assert not caption_team_conflicts(ge, AUTUMN, TEAMS)
    group = _photo("(L-R) Coaching staff, xavi8k, Autumn, udoTan, Coach FrosT, Kr1stal, and PatMen of Global Esports pose "
                   "for a photo at VALORANT Masters London")
    assert not caption_team_conflicts(group, AUTUMN, TEAMS)
