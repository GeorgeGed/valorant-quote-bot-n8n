"""The shared photo picker: one module decides who is in a frame, in both languages.

These are the same cases as the news desk's `valbot-n8n/code/test/code.test.mjs` ("identity: ..."), so a
rule that drifts in one language fails here. All three came from cards sent on 20 September 2026.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_images import identity  # noqa: E402

# Riot's own tagging on the Heretics vs NAVI frame that went out under a NAVI headline, caption and all.
TH_VS_NAVI = {"tags": "teamheretics th natusvincere navi thvsnavi wo0t"}
FIXTURE_CAPTION = "vct emea 2026 stage 2 play-ins day 5"
TEAMS = [
    {"code": "NAVI", "name": "Natus Vincere", "aliases": ["NAVI"]},
    {"code": "TH", "name": "Team Heretics", "aliases": ["Heretics"]},
]
PEOPLE = [{"handle": "wo0t", "team_code": "TH"}, {"handle": "ANGE1", "team_code": "NAVI"}]


def marks_for(code):
    return identity.other_side_marks(code, TEAMS, PEOPLE)


def test_fixture_photo_belongs_to_neither_side():
    assert identity.mentions_another_side(TH_VS_NAVI, marks_for("NAVI"), FIXTURE_CAPTION) is True
    assert identity.mentions_another_side(TH_VS_NAVI, marks_for("TH"), FIXTURE_CAPTION) is True
    clean = {"tags": "vctemea natusvincere ange1"}
    assert identity.mentions_another_side(clean, marks_for("NAVI"), "vct emea 2026 stage 2") is False


def test_other_team_named_in_prose_alone_still_refuses():
    photo = {"tags": "vctemea 2026"}
    assert identity.mentions_another_side(
        photo, marks_for("NAVI"), "Natus Vincere celebrate against Team Heretics") is True


def test_tags_match_as_whole_tokens_never_substrings():
    # The bug that put Hypoc, a caster, on a NAVI card: the tag list was joined into one string first,
    # so "navi" matched inside "vctemeavctemea2026stage2".
    event_only = {"tags": "vctemea vctemea2026stage2 hypoc caster"}
    assert "navi" not in identity.tag_tokens(event_only)
    assert identity.mentions_another_side(event_only, marks_for("TH"), "") is False
    assert identity.tagged_people(event_only, ["ANGE1", "wo0t"]) == []


def test_a_face_photo_names_exactly_one_player():
    squad = ["ANGE1", "Shao", "cNed"]
    assert identity.names_only_one_of({"tags": "vctemea natusvincere ange1"}, squad, ["wo0t", "Boo"]) is True
    assert identity.names_only_one_of({"tags": "vctemea natusvincere ange1 cned"}, squad, []) is False
    assert identity.names_only_one_of({"tags": "vctemea ange1 wo0t handshake"}, squad, ["wo0t"]) is False
    assert identity.names_only_one_of({"tags": "vctemea crowd"}, squad, []) is False


def test_accents_and_punctuation_fold_the_way_riot_tag_them():
    assert identity.tag_form("Paper Rex") == "paperrex"
    assert identity.fold("Michał Konkol") == "michalkonkol"
    assert identity.has_word("photo by Michal Konkol", "Michal Konkol") is True
    assert identity.has_word("vctemeavctemea2026", "navi") is False


def test_a_photo_from_the_csgo_career_is_not_a_valorant_photo():
    assert identity.photo_is_valorant_era("Subroza at BLAST Pro Series Copenhagen 2019.jpg") is False
    assert identity.photo_is_valorant_era("Subroza_IEM_Katowice_2018.jpg") is False
    assert identity.photo_is_valorant_era("Subroza at VCT Champions 2024.jpg") is True
    assert identity.photo_is_valorant_era("TSM Subroza.jpg") is True
    assert identity.photo_is_valorant_era("") is False


def test_the_biggest_published_size_wins_then_the_newest_frame():
    photo = {"url_l": "l.jpg", "width_l": "1024", "height_l": "683",
             "url_k": "k.jpg", "width_k": "2048", "height_k": "1365"}
    assert identity.best_size(photo)["width"] == 2048
    assert identity.best_size({"url_l": "l.jpg", "width_l": "1600", "height_l": "1067"})["width"] == 1600
    assert identity.best_size({"tags": "x"}) is None
    ranked = identity.rank_by_size_then_date([
        {"width": 1024, "landscape": True, "taken": "2026-09-01"},
        {"width": 2048, "landscape": True, "taken": "2024-01-01"},
    ])
    assert ranked[0]["width"] == 2048


def test_flickr_refuses_in_two_shapes_and_neither_means_no_photos():
    assert identity.flickr_refused([{"stat": "fail", "code": 105}]) is True
    assert identity.flickr_refused([{"stat": "ok", "photos": {"total": 0}},
                                    {"stat": "ok", "photos": {"total": 0}}]) is True
    assert identity.flickr_refused([{"stat": "ok", "photos": {"total": 0}},
                                    {"stat": "ok", "photos": {"total": 12}}]) is False
    assert identity.flickr_refused([]) is False


# Riot's standard caption: the subject first, the fixture afterwards. Reading the opponent's name as
# "somebody else's frame" cost T1 all twenty of their cards on George's deck of 28 September 2026.
T1_WARMUP = {
    "tags": "t1 vct vctpacific vctpacifickickoff kickoff valorant riotgames korea",
    "description": {"_content": 'T1 Yu "BuZz" Byung-chul in the warm-up room before their '
                                'match against BOOM Esports'},
}
SIDES = [
    {"code": "T1", "name": "T1", "aliases": ["T1"]},
    {"code": "BOOM", "name": "BOOM Esports", "aliases": ["BOOM"]},
]
SIDE_PEOPLE = [{"handle": "BuZz", "team_code": "T1"},
               {"handle": "NcSlasher", "team_code": "BOOM"}]


def test_a_teams_own_photo_survives_naming_the_opponent():
    ours = identity.own_side_marks("T1", SIDES, SIDE_PEOPLE)
    theirs = identity.other_side_marks("T1", SIDES, SIDE_PEOPLE)
    # The opponent IS mentioned, so the old rule alone refuses the frame.
    assert identity.mentions_another_side(T1_WARMUP, theirs) is True
    # T1 leads the caption, so the frame is theirs.
    assert identity.own_side_leads(T1_WARMUP, ours, theirs) is True


def test_the_opponents_photo_does_not_lead_with_us():
    ours = identity.own_side_marks("T1", SIDES, SIDE_PEOPLE)
    theirs = identity.other_side_marks("T1", SIDES, SIDE_PEOPLE)
    boom = {"tags": "", "description": {"_content": 'BOOM Esports Sheldon "NcSlasher" Andersen '
                                                   'seen discussing the game with T1'}}
    assert identity.own_side_leads(boom, ours, theirs) is False


def test_the_fixture_itself_is_still_nobodys_photo():
    """Naming our side first is not enough when the caption names no person: "FNATIC faces
    Sentinels onstage" is the fixture, and both teams are in the frame."""
    ours = identity.own_side_marks("T1", SIDES, SIDE_PEOPLE)
    theirs = identity.other_side_marks("T1", SIDES, SIDE_PEOPLE)
    fixture = {"tags": "", "description": {"_content": "T1 faces BOOM Esports onstage"}}
    assert identity.own_side_leads(fixture, ours, theirs) is False
    both = {"tags": "", "description": {"_content": "T1 and BOOM Esports are seen onstage"}}
    assert identity.own_side_leads(both, ours, theirs) is False


def test_a_fixture_caption_naming_nobody_still_leads_with_nobody():
    # The Heretics-under-a-NAVI-headline frame: both sides in the tags, event prose in the caption.
    ours = identity.own_side_marks("NAVI", TEAMS, PEOPLE)
    theirs = identity.other_side_marks("NAVI", TEAMS, PEOPLE)
    assert identity.own_side_leads(TH_VS_NAVI, ours, theirs, FIXTURE_CAPTION) is False
