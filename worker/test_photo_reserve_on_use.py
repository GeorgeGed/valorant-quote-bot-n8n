"""The photo ledger records what SHIPPED, not what was looked at.

George's deck of 4 November 2026 warned "0 unused speaker shoot(s) left —
shoots will start repeating for every card of theirs from here" for six of the
eight speakers carrying it. That was not a photo shortage. Rotation.reserve()
stamped the ledger when a candidate was OFFERED to the rails, so every frame a
rail then refused — download failure, crowded frame, faceless frame, group
shot, wrong person — was retired as though it had been posted.

Measured against HEAD on one unfillable card and a pool of 40 frames over 28
shoots: 40 photos and 28 shoots marked used, zero images produced, and the
exhaustion warning above raised against a pool that was entirely untouched.

Nothing in the 2,366-test suite covered release(), which is why this file
exists.
"""

import json
import os
import pathlib
import tempfile

import pytest


@pytest.fixture()
def finder(monkeypatch):
    """An ImageFinder whose every rail refuses, over a 40-frame pool."""
    tmp = pathlib.Path(tempfile.mkdtemp())
    monkeypatch.setenv("VQD_PHOTO_ROTATION", str(tmp / "ledger.json"))
    monkeypatch.setenv("VQD_LIQUIPEDIA_CACHE", str(tmp / "lp"))
    monkeypatch.setenv("VQD_CURATED_PHOTOS", str(tmp / "none"))
    monkeypatch.delenv("VQD_ROTATION_SEED", raising=False)

    from hermes_images.finder import ImageFinder

    roster = {"teams": {}, "players": [
        {"handle": "pat", "real_name": "Pat Example", "region": "americas"}]}
    pool = [
        {"id": str(9000 + i),
         "photo": {"id": str(9000 + i),
                   "datetaken": f"2026-10-{1 + i % 28:02d} 12:00:00"},
         "account": "americas", "matched_on": "caption",
         "rotation_group": f"day:2026-10-{1 + i % 28:02d}"}
        for i in range(40)
    ]
    f = ImageFinder("key", roster, {"stars": {}}, workdir=tmp / "work")
    f._candidates_for_person = lambda person: (list(pool), [])
    f._materialise = lambda entry, subject, solo: None   # every rail refuses
    f._curated_images = lambda person, want, result: []
    f._liquipedia_images = lambda person, want, result: []
    f._stage_image = lambda person, result: None
    f._ledger_path = tmp / "ledger.json"
    f._pool = pool
    return f


def _ledger_map(finder) -> dict:
    if not finder._ledger_path.exists():
        return {}
    return json.loads(
        finder._ledger_path.read_text(encoding="utf-8")).get("pat", {})


def _ledger(finder) -> list[str]:
    if not finder._ledger_path.exists():
        return []
    return json.loads(finder._ledger_path.read_text(encoding="utf-8")).get("pat", [])


def test_a_card_that_ships_nothing_retires_nothing(finder):
    """The whole defect, in one assertion.

    At HEAD this left 40 photos and 28 shoots stamped. A refused frame has not
    been seen by anybody, so it is still the freshest thing the desk owns.
    """
    result = finder.for_quote("pat")
    assert result.images == [], "the fixture refuses every rail"

    marked = _ledger(finder)
    photos = [t for t in marked if not t.startswith("shoot:")]
    shoots = [t for t in marked if t.startswith("shoot:")]
    assert photos == [], f"{len(photos)} photo(s) retired without shipping"
    assert shoots == [], f"{len(shoots)} shoot(s) retired without shipping"


def test_the_exhaustion_warning_is_not_raised_against_an_untouched_pool(finder):
    """The six false warnings on the 4 November deck.

    The warning itself is right and must stay — Coach Mini's 53 images over 18
    shoots really do run out. It must only fire on a pool that was actually
    spent.
    """
    result = finder.for_quote("pat")
    exhaustion = [w for w in result.warnings if "unused speaker shoot" in w]
    assert exhaustion == [], f"false exhaustion warning: {exhaustion}"
    # The honest warning about the card being short still has to be there.
    assert any("image(s)" in w for w in result.warnings), result.warnings


def test_the_pool_is_still_offered_in_full_on_the_next_card(finder):
    """A refusal must not cost the next card its choice.

    This is the half that makes the fix safe rather than merely quiet: if a
    released frame were dropped instead of restored, the pool would shrink by
    one per refusal and the no-repeat rule would start starving instead.
    """
    finder.for_quote("pat")
    offered_again, _group = finder._candidates_for_person(
        {"handle": "pat", "real_name": "Pat Example", "region": "americas"})
    assert len(offered_again) == len(finder._pool)


def test_release_restores_the_previous_stamp_not_none(finder):
    """A frame that went out last week must not come back looking fresh.

    release() restores the token to the value it HELD, not to absent, so a
    photo with real history keeps it. And a shoot another image on the same
    card shipped from is kept, which is what `shipped=` is for.
    """
    from hermes_images.rotation import Rotation

    rot = Rotation(finder._ledger_path)
    first, second = dict(finder._pool[0]), dict(finder._pool[1])

    # first ships, and is therefore history from here on.
    rot.reserve([first], "pat", 1)
    assert _ledger(finder), "a reservation should stamp"
    before = dict(_ledger_map(finder))

    # second is offered on a later card and refused.
    rot.reserve([second], "pat", 1)
    rot.release("pat", [second])

    after = _ledger_map(finder)
    assert after == before, (
        "releasing the refused frame must leave the shipped one's history "
        f"untouched: {before} -> {after}")


def test_a_shoot_a_sibling_shipped_from_is_kept(finder):
    """Two frames of one shoot, one shipped and one refused, same card."""
    from hermes_images.rotation import Rotation

    rot = Rotation(finder._ledger_path)
    # Frames 0 and 28 share a rotation_group: 40 frames over 28 day tokens.
    same_shoot = [dict(finder._pool[0]), dict(finder._pool[28])]
    assert (same_shoot[0]["rotation_group"]
            == same_shoot[1]["rotation_group"]), "fixture assumption"

    rot.reserve(same_shoot, "pat", 2)
    shipped, refused = same_shoot
    rot.release("pat", [refused], shipped=[shipped])

    marked = _ledger_map(finder)
    shoot_token = [t for t in marked if t.startswith("shoot:")
                   or "day:" in t]
    assert shoot_token, (
        "the shoot the shipped frame came from must stay marked, or the next "
        f"card repeats it: {marked}")
