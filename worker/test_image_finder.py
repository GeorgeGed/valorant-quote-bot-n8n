"""The two-image invariant, and the team lookups that feed it.

A card with one image is not publishable. Two failures used to produce one:
a team Riot never photograph (KC), and a team whose photos exist but whose
captions are event prose rather than a cast list.

These use a stub Flickr client, so no network and no API key.
"""

from __future__ import annotations

import json

import pytest

from hermes_images.finder import (
    ImageFinder,
    person_photo_allowed,
    photo_shoot_key,
)
from hermes_images.rotation import Rotation

ROSTER = {
    "teams": {
        "KC": {"name": "Karmine Corp", "region": "emea", "aliases": ["Karmine"]},
        "PRX": {"name": "Paper Rex", "region": "pacific", "aliases": ["PRX"]},
        "VIT": {"name": "Team Vitality", "region": "emea", "aliases": ["Vitality"]},
    },
    "players": [
        {"handle": "ardiis", "real_name": "Ardis Svarenieks", "team": "", "region": "emea"},
        {
            "handle": "TenZ",
            "real_name": "Tyson Ngo",
            "team": "",
            "region": "americas",
            "image_not_before": "2025-06-01",
            "blocked_image_ids": ["54405294217"],
            "blocked_image_terms": ["sentinels", "sen"],
            "allowed_image_ids": [
                "55346797444", "55149769521", "55146645877",
                "55144892177", "54953128555", "54952004017",
            ],
        },
        {"handle": "Derke", "real_name": "Nikita Sirmitev", "team": "VIT"},
        {"handle": "Chronicle", "real_name": "Timofey Khromov", "team": "VIT"},
        {"handle": "Avez", "real_name": "Hazem Khaled", "team": "KC"},
    ],
}
STARS = {"stars": {"VIT": ["Derke", "Chronicle"], "KC": ["Avez"]}}

EVENT_PROSE = ("Berlin, Germany - July 15 --- during the 2024 VCT EMEA Stage 2 "
               "Playoffs at the Riot Games Arena. (Photo by Riot Games)")


def make_photo(pid, tags="", description=EVENT_PROSE,
               dateupload: int | str = "1700000000", datetaken: str = ""):
    photo = {"id": str(pid), "title": "VCT EMEA", "tags": tags, "owner": "riot",
             "license": "0", "dateupload": str(dateupload),
             "description": {"_content": description},
             "url_l": f"https://example.invalid/{pid}.jpg"}
    if datetaken:
        photo["datetaken"] = datetaken
    return photo


class StubFlickr:
    """Returns canned photos; records nothing, downloads nothing."""

    def __init__(self, by_query):
        self.by_query = by_query
        self.calls = []

    def search(self, account, text, per_page=40, page=1):
        self.calls.append((account, text))
        return self.by_query.get(text, [])

    def licences(self):
        return {"0": ("All Rights Reserved", "")}

    def download(self, photo, dest):
        return None          # nothing materialises; we assert on candidates


@pytest.fixture
def finder(tmp_path):
    found = ImageFinder("key", ROSTER, STARS, workdir=tmp_path)
    return found


def test_team_photo_found_via_tags_when_caption_is_event_prose(finder):
    """Riot tag 'teamvitality' even when the caption names nobody.

    Requiring the team name in the description alone returned zero candidates
    for teams whose photos are captioned as event prose.
    """
    finder.flickr = StubFlickr({"Team Vitality": [
        make_photo(1, tags="valorant vctemea teamvitality derke"),
        make_photo(2, tags="valorant vctemea teamvitality chronicle"),
    ]})
    solo, group = finder._candidates_for_team("VIT", "Team Vitality")
    assert len(solo) == 2
    assert {e["who"] for e in solo} == {"derke", "chronicle"}


def test_star_ranking_still_orders_the_team_pool(finder):
    """stars.json puts Derke first, so his photo leads."""
    finder.flickr = StubFlickr({"Team Vitality": [
        make_photo(1, tags="valorant teamvitality chronicle"),
        make_photo(2, tags="valorant teamvitality derke"),
    ]})
    solo, _ = finder._candidates_for_team("VIT", "Team Vitality")
    assert solo[0]["who"] == "derke"


def test_another_teams_photo_is_not_claimed(finder):
    """A Paper Rex photo must not be returned for a Vitality card."""
    finder.flickr = StubFlickr({"Team Vitality": [
        make_photo(1, tags="valorant vctpacific paperrex something"),
    ]})
    solo, group = finder._candidates_for_team("VIT", "Team Vitality")
    assert solo == [] and group == []


def test_person_image_policy_blocks_sen_kit_and_stale_tenz_photos(finder):
    after_cutoff = 1_780_000_000
    before_cutoff = 1_740_000_000
    exact_visually_verified_sen = make_photo(
        54405294217,
        tags="tenz vctamericas kickoff",
        description="Co-streamer TenZ at VCT Americas Kickoff",
        dateupload=after_cutoff,
    )
    metadata_sen = make_photo(
        999,
        tags="tenz sentinels valorantchampions",
        description="TenZ of Sentinels at VALORANT Champions",
        dateupload=after_cutoff,
    )
    stale_casual = make_photo(
        998,
        tags="tenz costreamer",
        description="TenZ co-streaming in casual clothing",
        dateupload=before_cutoff,
    )
    current_casual = make_photo(
        55346797444,
        tags="tenz masterssantiago costreamer",
        description="Esports costreamer TenZ at VALORANT Masters Santiago",
        dateupload=after_cutoff,
    )
    finder.flickr = StubFlickr({
        "TenZ": [exact_visually_verified_sen, metadata_sen, stale_casual,
                 current_casual],
        "Tyson Ngo": [],
    })

    solo, group = finder._candidates_for_person(finder.person("TenZ"))

    assert [entry["id"] for entry in solo + group] == ["55346797444"]


def test_person_image_policy_uses_capture_date_not_recent_upload(finder):
    archival_sen_photo = make_photo(
        777,
        tags="tenz costreamer",
        description="TenZ archive uploaded for a current event",
        dateupload=1_780_000_000,
        datetaken="2024-09-01 12:00:00",
    )
    assert not person_photo_allowed(finder.person("TenZ"), archival_sen_photo)


def test_person_image_policy_rejects_malformed_capture_date(finder):
    malformed_capture = make_photo(
        55346797444,
        tags="tenz costreamer",
        description="TenZ at a current VALORANT event",
        dateupload=1_780_000_000,
        datetaken="not-a-capture-date",
    )
    assert not person_photo_allowed(finder.person("TenZ"), malformed_capture)


def test_tenz_unknown_photo_waits_for_visual_approval(finder):
    unknown_current_photo = make_photo(
        774,
        tags="tenz costreamer",
        description="TenZ at a current VALORANT event",
        dateupload=1_780_000_000,
        datetaken="2026-05-01 12:00:00",
    )
    assert not person_photo_allowed(
        finder.person("TenZ"), unknown_current_photo)


def test_malformed_visual_allowlist_fails_closed(finder):
    person = dict(finder.person("TenZ"))
    person["allowed_image_ids"] = "55346797444"
    approved = make_photo(
        55346797444,
        tags="tenz costreamer",
        description="TenZ at a current VALORANT event",
        dateupload=1_780_000_000,
        datetaken="2026-05-01 12:00:00",
    )
    assert not person_photo_allowed(person, approved)


def test_sen_term_is_word_bounded_in_person_image_policy(finder):
    actual_sen = make_photo(
        55346797444,
        tags="tenz sen valorant",
        description="TenZ at a SEN event",
        dateupload=1_780_000_000,
        datetaken="2026-05-01 12:00:00",
    )
    innocent_presence = make_photo(
        55149769521,
        tags="tenz costreamer",
        description="TenZ presence at Masters Santiago",
        dateupload=1_780_000_000,
        datetaken="2026-05-01 12:00:00",
    )
    person = finder.person("TenZ")
    assert not person_photo_allowed(person, actual_sen)
    assert person_photo_allowed(person, innocent_presence)


def test_global_blocked_photo_cannot_return_through_team_pool(tmp_path):
    import copy

    roster = copy.deepcopy(ROSTER)
    roster["teams"]["SEN"] = {
        "name": "Sentinels", "region": "americas", "aliases": ["SEN"],
    }
    next(player for player in roster["players"]
         if player["handle"] == "TenZ")["team"] = "SEN"
    found = ImageFinder("key", roster, STARS, workdir=tmp_path)
    bad = make_photo(
        54405294217,
        tags="tenz sentinels valorant",
        description="TenZ of Sentinels at VALORANT Champions",
        dateupload=1_780_000_000,
        datetaken="2024-09-01 12:00:00",
    )
    found.flickr = StubFlickr({"Sentinels": [bad]})

    solo, group = found._candidates_for_team("SEN", "Sentinels")
    assert solo == [] and group == []


def test_shoot_identity_uses_capture_day_not_upload_day():
    same_shoot_first = make_photo(
        701, dateupload=1_780_000_000, datetaken="2026-04-15 10:00:00")
    same_shoot_reupload = make_photo(
        702, dateupload=1_780_500_000, datetaken="2026-04-15 18:00:00")
    different_shoot_same_upload = make_photo(
        703, dateupload=1_780_000_000, datetaken="2026-04-16 10:00:00")

    def shoot_key(photo: dict) -> str:
        return photo_shoot_key({"id": photo["id"], "photo": photo})

    assert shoot_key(same_shoot_first) == shoot_key(same_shoot_reupload)
    assert shoot_key(same_shoot_first) != shoot_key(different_shoot_same_upload)


def test_concurrent_reservations_never_select_the_same_shoot(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / "used.json"
    barrier = Barrier(2)
    candidates = [
        {"id": str(index), "rotation_group": f"shoot-{index}"}
        for index in range(1, 5)
    ]

    def choose() -> list[dict]:
        rotation = Rotation(path)
        barrier.wait()
        return rotation.reserve(candidates, "TenZ", 2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [future.result() for future in (
            pool.submit(choose), pool.submit(choose))]

    assert {item["id"] for item in first}.isdisjoint(
        {item["id"] for item in second})
    assert {item["rotation_group"] for item in first}.isdisjoint(
        {item["rotation_group"] for item in second})


def test_separate_processes_never_reserve_the_same_shoot(tmp_path):
    """The flock contract must serialize independent worker processes."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / "used.json"
    gate = tmp_path / "start"
    module_dir = str(Path(__file__).parent)
    script = f"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, {module_dir!r})
from hermes_images.rotation import Rotation
path = Path({str(path)!r})
gate = Path({str(gate)!r})
while not gate.exists():
    time.sleep(0.01)
original = Rotation._read
def slow_read(self):
    state = original(self)
    time.sleep(0.25)
    return state
Rotation._read = slow_read
candidates = [
    {{"id": str(index), "rotation_group": f"shoot-{{index}}"}}
    for index in range(1, 5)
]
picked = Rotation(path).reserve(candidates, "TenZ", 2)
print(json.dumps(picked))
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ.copy(),
        )
        for _ in range(2)
    ]
    gate.write_text("go", encoding="utf-8")
    outputs = []
    try:
        for process in processes:
            stdout, stderr = process.communicate(timeout=10)
            assert process.returncode == 0, stderr
            outputs.append(json.loads(stdout))
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)

    first_groups = {item["rotation_group"] for item in outputs[0]}
    second_groups = {item["rotation_group"] for item in outputs[1]}
    assert first_groups.isdisjoint(second_groups)


def test_concurrent_finders_reserve_before_materialising(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from threading import Barrier

    from hermes_images.finder import Image

    photos = [
        make_photo(800 + index, tags="ardiis", dateupload=1_780_000_000 + index)
        for index in range(4)
    ]
    barrier = Barrier(2)
    original_order = Rotation.order

    def racing_order(rotation, candidates, key):
        ordered = original_order(rotation, candidates, key)
        barrier.wait(timeout=5)
        return ordered

    monkeypatch.setattr(Rotation, "order", racing_order)

    def build() -> ImageFinder:
        found = ImageFinder("key", ROSTER, STARS, workdir=tmp_path)
        found.flickr = StubFlickr({"ardiis": photos, "Ardis Svarenieks": []})

        def materialise(entry, subject, solo):
            return Image(
                path=Path(f"/tmp/{entry['id']}.jpg"), photo_id=entry["id"],
                subject=subject, solo=solo, account="americas",
                uploaded="2026-01-01", licence="ARR", page_url="",
            )

        found._materialise = materialise
        return found

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in (
            pool.submit(build().for_quote, "ardiis"),
            pool.submit(build().for_quote, "ardiis"),
        )]

    first_ids = {image.photo_id for image in results[0].images}
    second_ids = {image.photo_id for image in results[1].images}
    assert len(first_ids) == len(second_ids) == 2
    assert first_ids.isdisjoint(second_ids)


def test_short_alias_does_not_match_inside_a_longer_tag(finder):
    """'KC' must not match inside 'kcorp-fanclub' or similar noise."""
    finder.flickr = StubFlickr({"Karmine Corp": [
        make_photo(1, tags="valorant kcorpfanclub emea"),
    ]})
    solo, group = finder._candidates_for_team("KC", "Karmine Corp")
    assert solo == [] and group == []


def test_tenz_allowlist_also_blocks_unapproved_team_pool_photos(
        finder, monkeypatch):
    from hermes_images.finder import Image
    from pathlib import Path

    approved = [
        make_photo(
            55346797444,
            tags="tenz valorant",
            datetaken="2026-06-20 12:00:00",
        ),
        make_photo(
            55149769521,
            tags="tenz valorant",
            datetaken="2026-03-15 12:00:00",
        ),
    ]
    unapproved_team_photo = make_photo(
        775,
        tags="valorant karminecorp avez",
        datetaken="2026-05-01 12:00:00",
    )
    finder.flickr = StubFlickr({
        "TenZ": approved,
        "Tyson Ngo": [],
        "Karmine Corp": [unapproved_team_photo],
    })

    def fake_materialise(entry, subject, solo):
        return Image(
            path=Path(f"/tmp/{entry['id']}.jpg"),
            photo_id=entry["id"], subject=subject, solo=solo,
            account="americas", uploaded="2026-01-01", licence="ARR",
            page_url="",
        )

    monkeypatch.setattr(finder, "_materialise", fake_materialise)
    result = finder.for_quote("TenZ", about_team="Karmine Corp")
    assert result.complete, result.warnings
    assert {image.photo_id for image in result.images} == {
        "55346797444", "55149769521",
    }


def test_a_card_never_ships_with_one_image(finder, monkeypatch):
    """When the subject team has no photo, the speaker fills the second slot.

    KC is the real case: Riot have no photos of the current squad, so the card
    used to come back with a single image and a warning.
    """
    photos = [make_photo(10 + n, tags=f"valorant emea ardiis") for n in range(4)]
    finder.flickr = StubFlickr({"ardiis": photos, "Ardis Svarenieks": [],
                                "Karmine Corp": []})

    built = []

    def fake_materialise(entry, subject, solo):
        from hermes_images.finder import Image
        from pathlib import Path
        image = Image(path=Path(f"/tmp/{entry['id']}.jpg"), photo_id=entry["id"],
                      subject=subject, solo=solo, account="emea",
                      uploaded="2026-01-01", licence="ARR", page_url="")
        built.append(image)
        return image

    monkeypatch.setattr(finder, "_materialise", fake_materialise)

    result = finder.for_quote("ardiis", about_team="Karmine Corp")
    assert result.complete, result.warnings
    assert len(result.images) == 2
    # Both of the speaker, and NOT the same photo twice.
    assert all(i.subject == "ardiis" for i in result.images)
    assert result.images[0].photo_id != result.images[1].photo_id
    assert any("no usable photo found for Karmine Corp" in w for w in result.warnings)


def test_team_rotation_uses_fresh_group_before_repeating_solo(
        finder, monkeypatch):
    from hermes_images.finder import Image
    from pathlib import Path

    solo = make_photo(401, tags="valorant teamvitality derke")
    group = make_photo(402, tags="valorant teamvitality derke chronicle")
    finder.flickr = StubFlickr({"Team Vitality": [solo, group]})

    def fake_materialise(entry, subject, solo):
        return Image(
            path=Path(f"/tmp/{entry['id']}.jpg"),
            photo_id=entry["id"], subject=subject, solo=solo,
            account="emea", uploaded="2026-01-01", licence="ARR",
            page_url="",
        )

    monkeypatch.setattr(finder, "_materialise", fake_materialise)
    first = finder._team_image("VIT", "Team Vitality")
    second = finder._team_image("VIT", "Team Vitality")
    assert first is not None and second is not None
    assert [first.photo_id, second.photo_id] == ["401", "402"]


def test_missing_team_photo_uses_fresh_group_before_repeating_solo(
        finder, monkeypatch):
    from hermes_images.finder import Image
    from pathlib import Path

    solo = make_photo(301, tags="valorant ardiis")
    group = make_photo(
        302,
        tags="valorant ardiis derke",
        description="ardiis and Derke pose after the match",
    )
    finder.flickr = StubFlickr({
        "ardiis": [solo, group],
        "Ardis Svarenieks": [],
        "Karmine Corp": [],
    })

    def fake_materialise(entry, subject, solo):
        return Image(
            path=Path(f"/tmp/{entry['id']}.jpg"),
            photo_id=entry["id"], subject=subject, solo=solo,
            account="emea", uploaded="2026-01-01", licence="ARR",
            page_url="",
        )

    monkeypatch.setattr(finder, "_materialise", fake_materialise)
    result = finder.for_quote("ardiis", about_team="Karmine Corp")
    assert result.complete, result.warnings
    assert [image.photo_id for image in result.images] == ["301", "302"]


def test_fresh_group_photo_precedes_repeated_solo_photo(finder, monkeypatch):
    from hermes_images.finder import Image
    from pathlib import Path

    solo = make_photo(201, tags="valorant ardiis")
    group = make_photo(
        202,
        tags="valorant ardiis derke",
        description="ardiis and Derke pose after the match",
    )
    finder.flickr = StubFlickr({
        "ardiis": [solo, group],
        "Ardis Svarenieks": [],
    })
    finder.rotation.remember("ardiis", ["201"])

    def fake_materialise(entry, subject, solo):
        return Image(
            path=Path(f"/tmp/{entry['id']}.jpg"),
            photo_id=entry["id"], subject=subject, solo=solo,
            account="emea", uploaded="2026-01-01", licence="ARR",
            page_url="",
        )

    monkeypatch.setattr(finder, "_materialise", fake_materialise)
    result = finder.for_quote("ardiis")
    assert [image.photo_id for image in result.images] == ["202", "201"]


def test_rotation_persists_and_uses_distinct_shoots_across_builds(
        tmp_path, monkeypatch):
    from pathlib import Path

    from hermes_images.finder import Image

    photos = []
    for first_id, timestamp in (
        (11, 1_780_000_000),
        (21, 1_779_900_000),
        (31, 1_779_800_000),
        (41, 1_779_700_000),
    ):
        photos.extend([
            make_photo(first_id, tags="tenz costreamer",
                       description="TenZ at a VCT event",
                       dateupload=timestamp),
            make_photo(first_id + 1, tags="tenz costreamer",
                       description="TenZ at the same VCT event",
                       dateupload=timestamp + 60),
        ])

    test_roster = json.loads(json.dumps(ROSTER))
    next(player for player in test_roster["players"]
         if player["handle"] == "TenZ")["allowed_image_ids"] = [
             str(photo["id"]) for photo in photos
         ]
    def build_finder():
        found = ImageFinder("key", test_roster, STARS, workdir=tmp_path)
        found.flickr = StubFlickr({"TenZ": photos, "Tyson Ngo": []})  # type: ignore[assignment]

        def materialise(entry, subject, solo):
            return Image(
                path=Path(f"/tmp/{entry['id']}.jpg"),
                photo_id=entry["id"], subject=subject, solo=solo,
                account="americas", uploaded="2026-01-01", licence="ARR",
                page_url="",
            )

        monkeypatch.setattr(found, "_materialise", materialise)
        return found

    first = build_finder().for_quote("TenZ")
    second = build_finder().for_quote("TenZ")
    third = build_finder().for_quote("TenZ")

    assert [image.photo_id for image in first.images] == ["12", "22"]
    assert [image.photo_id for image in second.images] == ["32", "42"]
    # Only after all four shoots have appeared may the least-recent shoots
    # return, and then with their still-unused alternate frames.
    assert [image.photo_id for image in third.images] == ["11", "21"]
    persisted = json.loads((tmp_path / "used.json").read_text())
    assert len([key for key in persisted["tenz"] if key.startswith("shoot:")]) == 4


# The second image for a speaker with no second photo.
#
# Subroza retired before Riot's Flickr accounts existed, has zero photos on any
# of them, and his VALORANT Liquipedia page holds one usable file. The slot
# used to be filled from his Counter-Strike page: the right man at a 2019
# CS:GO event, on a VALORANT quote card. The room is the one image that
# cannot be wrong about who said something.

class DownloadingStub(StubFlickr):
    def download(self, photo, dest):
        from PIL import Image as PILImage

        dest.parent.mkdir(parents=True, exist_ok=True)
        PILImage.new("RGB", (1200, 800), (40, 40, 48)).save(dest, "JPEG")
        return dest


def test_a_stage_photo_fills_the_second_slot(finder, tmp_path):
    from hermes_images.finder import Result

    stage = make_photo(77, tags="valorant vctamericas arena crowd riotgamesarena")
    stage["title"] = "VCT Americas — the arena before the final"
    finder.flickr = DownloadingStub({"arena crowd": [stage]})
    result = Result(images=[], warnings=[])

    image = finder._stage_image({"handle": "Subroza", "region": "americas"}, result)

    assert image is not None
    from hermes_images.finder import STAGE_SUBJECT

    assert image.subject == STAGE_SUBJECT, "a stage photo claims nobody"
    assert image.solo is False
    assert any("stage photo" in w for w in result.warnings), \
        "the card must say the second image is not the speaker"


def test_a_stage_search_never_returns_a_photo_of_a_player(finder):
    """A frame tagged with a player is a photo OF that player, not of the room."""
    from hermes_images.finder import Result

    tagged = make_photo(78, tags="valorant arena stage derke vctemea")
    finder.flickr = DownloadingStub({"arena crowd": [tagged], "main stage": [], "arena": []})
    result = Result(images=[], warnings=[])

    assert finder._stage_image({"handle": "Subroza", "region": "emea"}, result) is None


def test_a_frame_that_is_not_the_room_is_not_a_stage_photo(finder):
    from hermes_images.finder import Result

    portrait = make_photo(79, tags="valorant vctamericas portrait media day")
    portrait["title"] = "Media day portraits"
    finder.flickr = DownloadingStub({"arena crowd": [portrait], "main stage": [], "arena": []})
    result = Result(images=[], warnings=[])

    assert finder._stage_image({"handle": "Subroza", "region": "americas"}, result) is None


def test_a_stage_photo_is_not_flagged_as_a_group_shot():
    """"Check the right person is centred" is nonsense for a photo of the room."""
    from hermes_images.finder import STAGE_SUBJECT, Image as Found, group_warning

    def frame(subject, solo):
        return Found(path=None, photo_id="77", subject=subject, solo=solo, account="global",
                     uploaded="", licence="", page_url="", matched_on="")

    assert group_warning(frame(STAGE_SUBJECT, False)) is None
    assert group_warning(frame("Subroza", True)) is None
    assert "GROUP shot" in group_warning(frame("Subroza", False))


def test_a_fixture_photo_is_not_a_photo_of_either_team(finder):
    """20 September 2026: a NAVI card went out fronted by Team Heretics celebrating.

    The frame was from Heretics vs NAVI — Riot tag both sides and caption it with event prose, so the
    opponent appears only in the tags. This is the same case as the news desk's
    "identity: a fixture photo belongs to neither side" test.
    """
    finder.flickr = StubFlickr({"Team Vitality": [
        make_photo(1, tags="valorant vctemea teamvitality paperrex vitvsprx derke"),
        make_photo(2, tags="valorant vctemea teamvitality chronicle"),
    ]})
    solo, group = finder._candidates_for_team("VIT", "Team Vitality")
    assert [e["id"] for e in solo] == ["2"], "the fixture frame belongs to neither side"
    assert not group


def test_another_teams_player_in_the_tags_also_refuses_the_frame(finder):
    """The opponent is often tagged by player, not by team."""
    finder.flickr = StubFlickr({"Team Vitality": [
        make_photo(1, tags="valorant vctemea teamvitality derke avez"),
    ]})
    solo, group = finder._candidates_for_team("VIT", "Team Vitality")
    assert not solo and not group, "Avez plays for Karmine Corp, so this is a fixture frame"


def test_the_more_recent_shoot_beats_the_star_from_an_older_one(finder):
    """George, 28 September 2026: "always rotate images and use modern/updated ones".

    Both frames are from 2026, so ranking by season put the Kickoff photo of a star
    ahead of a Champions photo of a squad-mate — a T1 card in February's kit while
    this week's frames sat unused.
    """
    finder.flickr = StubFlickr({"Team Vitality": [
        make_photo(1, tags="valorant teamvitality derke", datetaken="2026-02-10 12:00:00"),
        make_photo(2, tags="valorant teamvitality chronicle", datetaken="2026-09-27 12:00:00"),
    ]})
    solo, _ = finder._candidates_for_team("VIT", "Team Vitality")
    assert [e["id"] for e in solo] == ["2", "1"]


def test_a_teams_own_frame_survives_a_caption_naming_the_opponent(finder):
    """Riot caption the subject first: "Team Vitality ... against Karmine Corp"."""
    finder.flickr = StubFlickr({"Team Vitality": [
        make_photo(1, tags="valorant vctemea",
                   description="Team Vitality Derke seen onstage before their match "
                               "against Karmine Corp"),
    ]})
    solo, group = finder._candidates_for_team("VIT", "Team Vitality")
    assert len(solo) + len(group) == 1


def test_the_opponents_frame_is_still_refused(finder):
    finder.flickr = StubFlickr({"Team Vitality": [
        make_photo(1, tags="valorant vctemea karminecorp",
                   description="Karmine Corp Avez celebrates against Team Vitality"),
    ]})
    solo, group = finder._candidates_for_team("VIT", "Team Vitality")
    assert (solo, group) == ([], [])


def test_a_team_frame_naming_no_player_counts_as_a_group_photo(finder):
    """Riot photograph the China teams without naming anyone, and the desk has no
    China squads seeded: six JDG cards and three EDG cards shipped with no team
    photo at all on the deck of 28 September 2026."""
    finder.flickr = StubFlickr({"Paper Rex": [
        make_photo(1, tags="valorant paperrex",
                   description="Paper Rex celebrate onstage during VALORANT Champions"),
    ]})
    solo, group = finder._candidates_for_team("PRX", "Paper Rex")
    assert (len(solo), len(group)) == (0, 1)
    assert group[0]["matched_on"] == "team caption, no player named"


def test_a_crowd_photo_that_merely_mentions_the_team_is_not_a_team_photo(finder):
    finder.flickr = StubFlickr({"Paper Rex": [
        make_photo(1, tags="valorant",
                   description="VALORANT fans working on their Paper Rex fan signs"),
    ]})
    solo, group = finder._candidates_for_team("PRX", "Paper Rex")
    assert (solo, group) == ([], [])


def test_an_alias_is_searched_when_the_roster_name_finds_nothing(finder):
    """"JD Mall JDG Esports" returns nothing on Flickr; its own alias returns a full
    page, which is why six JDG cards had no team photo."""
    finder.flickr = StubFlickr({"Karmine": [
        make_photo(1, tags="valorant karminecorp avez"),
    ]})
    solo, _ = finder._candidates_for_team("KC", "Karmine Corp")
    assert [e["id"] for e in solo] == ["1"]
    assert ("emea", "Karmine Corp") in finder.flickr.calls
    assert ("emea", "Karmine") in finder.flickr.calls


# ---------------------------------------------------------------- page size
#
# 15 October 2026. George's deck carried three "0 unused speaker shoot(s) left"
# warnings while Riot hold hundreds of photographs of those speakers. The cause
# was POOL_PER_SEARCH, which asked for one page of 40 per account and query and
# never turned the page, so a library of 632 became a pool of 12 shoots.

class PagedStub(StubFlickr):
    """A library bigger than one page, served honestly by per_page."""

    def __init__(self, text, photos):
        super().__init__({})
        self.library = photos
        self.text = text
        self.pages_asked = []

    def search(self, account, text, per_page=40, page=1):
        self.calls.append((account, text))
        self.pages_asked.append(per_page)
        if text != self.text:
            return []
        start = (page - 1) * per_page
        return self.library[start:start + per_page]


def _one_shoot_each(handle, count):
    """`count` photos of one person, each on its own day, so each is a shoot."""
    return [
        make_photo(f"p{i}",
                   description=(f"{handle} of Team Vitality competes onstage at VALORANT "
                                f"Champions on October {1 + i % 28:02d}, 2026 in Berlin, Germany."),
                   datetaken=f"2026-{1 + (i % 9):02d}-{1 + (i % 28):02d} 12:00:00")
        for i in range(count)
    ]


def test_a_speaker_with_a_deep_library_is_not_reported_exhausted(tmp_path):
    """90 shoots in the library must not come back as nothing left to use.

    At POOL_PER_SEARCH = 40 this speaker reported zero unused shoots while most
    of their library had never been seen. The finder has to ask for a page big
    enough that the rotation has something to choose from.
    """
    from hermes_images import finder as finder_module

    handle = "Chronicle"
    library = _one_shoot_each(handle, 90)
    stub = PagedStub(handle, library)
    found = ImageFinder("key", ROSTER, STARS, workdir=tmp_path)
    found.flickr = stub

    person = found.person(handle)
    assert person is not None, "fixture roster must carry this handle"
    solo, group = found._candidates_for_person(person)
    candidates = solo + group

    assert stub.pages_asked, "the finder never searched"
    assert min(stub.pages_asked) >= 100, (
        f"asked Flickr for {min(stub.pages_asked)} per page; a page that small is "
        f"what made a deep library look exhausted")
    assert found.rotation.unused_group_count(candidates, handle) > 2, (
        "a speaker with 90 unused shoots must not be reported as out of photos")


def test_the_page_size_is_the_one_the_module_publishes(tmp_path):
    """The constant and the call stay in step, so neither drifts alone."""
    from hermes_images import finder as finder_module

    handle = "Chronicle"
    stub = PagedStub(handle, _one_shoot_each(handle, 5))
    found = ImageFinder("key", ROSTER, STARS, workdir=tmp_path)
    found.flickr = stub
    found._candidates_for_person(found.person(handle))

    assert set(stub.pages_asked) == {finder_module.POOL_PER_SEARCH}
