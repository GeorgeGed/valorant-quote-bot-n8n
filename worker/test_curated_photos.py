"""Subroza had one photograph, so every card of his showed the same face.

George, 28 October 2026: "the subroza images are the same each time - rotate and find more - make
them into 5:7 and rotate". Rotation was never broken for him; the pool was one deep. These tests pin
the curated set that fills it, and the one property that matters: two cards in a row must not show
the same session, however many times a designer re-backgrounded it.
"""

import json

import pytest

from hermes_images.finder import ImageFinder

ROSTER = {"players": [{"handle": "Subroza", "team": "TSM"}], "teams": {}}


def _manifest(tmp_path, entries):
    curated = tmp_path / "curated"
    (curated / "subroza").mkdir(parents=True)
    for entry in entries:
        # A real JPEG, so faces.detect and the copy both behave as they do in production.
        src = curated / entry["file"]
        src.write_bytes(_JPEG)
    (curated / "manifest.json").write_text(json.dumps({"subroza": entries}))
    return curated


# Smallest valid JPEG the decoder will open; no face, which the tests that need one monkeypatch around.
_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300ff"
    "ffffffffffffffffffffffffffffffffffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffffffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffffffffffffffffffffffff"
    "ffc2000b080001000101011100ffc40014000100000000000000"
    "000000000000000009ffda0008010100000131ffd9")


def _finder(tmp_path, curated, monkeypatch):
    monkeypatch.setenv("VQD_CURATED_PHOTOS", str(curated))
    monkeypatch.setenv("VQD_PHOTO_ROTATION", str(tmp_path / "used.json"))
    finder = ImageFinder("key", ROSTER, {}, workdir=tmp_path / "work")
    # The crop and the face rails are exercised by their own tests; here the question is which
    # photograph gets chosen, so every frame is treated as one clear face.
    monkeypatch.setattr("hermes_images.finder.faces.detect", lambda p: [])
    monkeypatch.setattr("hermes_images.finder.faces.crowded", lambda f: False)
    monkeypatch.setattr("hermes_images.finder.faces.faceless", lambda f: False)
    return finder


def _entry(name, shoot, taken="2021-07-31", enabled=True):
    return {"id": name, "file": f"subroza/{name}.jpg", "shoot": shoot, "taken": taken,
            "source": "https://example.test/" + name, "credit": "test", "enabled": enabled}


class Result:
    def __init__(self):
        self.images = []
        self.warnings = []


def test_four_frames_of_one_session_are_one_look(tmp_path, monkeypatch):
    """The TSM portrait, re-backgrounded three times, must not count as four photos."""
    curated = _manifest(tmp_path, [
        _entry("tsm-white", "tsm-studio-2021"),
        _entry("tsm-red", "tsm-studio-2021"),
        _entry("splave", "tsm-studio-2021"),
        _entry("oneesports", "riot-film-2022", taken="2022-05-01"),
    ])
    finder = _finder(tmp_path, curated, monkeypatch)
    person = {"handle": "Subroza"}

    first = finder._curated_images(person, 1, Result())
    second = finder._curated_images(person, 1, Result())
    assert len(first) == 1 and len(second) == 1
    shoots = {first[0].photo_id, second[0].photo_id}
    assert len(shoots) == 2, "two cards in a row took the same photograph"
    # The newest unused session leads, then the other one: never the same session twice running.
    assert first[0].photo_id == "curated:oneesports"
    assert second[0].photo_id.startswith("curated:tsm-")


def test_a_parked_photo_is_never_chosen(tmp_path, monkeypatch):
    """enabled=false is how George keeps a photo on file without it reaching a card."""
    curated = _manifest(tmp_path, [
        _entry("oneesports", "riot-film-2022"),
        _entry("cloud9-redbull", "cloud9-csgo", taken="2019-06-01", enabled=False),
    ])
    finder = _finder(tmp_path, curated, monkeypatch)
    picked = finder._curated_images({"handle": "Subroza"}, 5, Result())
    assert [i.photo_id for i in picked] == ["curated:oneesports"]


def test_no_manifest_is_not_an_error(tmp_path, monkeypatch):
    """Everyone except Subroza has none of this, and their cards must be untouched."""
    monkeypatch.setenv("VQD_CURATED_PHOTOS", str(tmp_path / "nothing-here"))
    monkeypatch.setenv("VQD_PHOTO_ROTATION", str(tmp_path / "used.json"))
    finder = ImageFinder("key", ROSTER, {}, workdir=tmp_path / "work")
    assert finder._curated_images({"handle": "Subroza"}, 2, Result()) == []


def test_a_photo_already_on_the_card_is_not_offered_again(tmp_path, monkeypatch):
    curated = _manifest(tmp_path, [
        _entry("oneesports", "riot-film-2022", taken="2022-05-01"),
        _entry("tsm-white", "tsm-studio-2021"),
    ])
    finder = _finder(tmp_path, curated, monkeypatch)
    result = Result()
    first = finder._curated_images({"handle": "Subroza"}, 1, result)
    result.images.extend(first)
    second = finder._curated_images({"handle": "Subroza"}, 1, result)
    assert second and second[0].photo_id != first[0].photo_id


def test_the_real_manifest_on_this_machine_is_valid(tmp_path):
    """The file George actually ships, read the way the finder reads it."""
    import pathlib
    real = pathlib.Path.home() / "vqd-data" / "curated" / "manifest.json"
    if not real.is_file():
        pytest.skip("curated set not installed on this machine")
    data = json.loads(real.read_text())
    entries = data.get("subroza") or []
    assert entries, "the manifest names no Subroza photos"
    for entry in entries:
        assert (real.parent / entry["file"]).is_file(), f"{entry['file']} is missing"
        assert entry["shoot"], f"{entry['id']} has no shoot, so rotation cannot group it"
    enabled = [e for e in entries if e["enabled"]]
    assert len({e["shoot"] for e in enabled}) >= 2, \
        "every enabled photo is from one session, which is the problem this set exists to fix"


# --------------------------------------------------------------------------------------------
# Two streamers George added on 28 October 2026, verified against vlr.gg because Liquipedia was
# rate-limiting. Both vlr.gg pages carry the exact Twitch channel he gave, which is what ties the
# page to the channel rather than to a player who happens to share a handle.
# --------------------------------------------------------------------------------------------

def _roster():
    import json as _json
    import pathlib as _pathlib
    return _json.loads((_pathlib.Path(__file__).parent / "hermes_images" / "assets"
                        / "roster.json").read_text())["players"]


@pytest.mark.parametrize("handle,real_name,flag", [
    ("yay", "Jaccob Whiteaker", "🇺🇸"),
    ("florescent", "Ava Eugene", "🇻🇳"),
])
def test_the_new_streamers_are_in_the_roster_with_a_verified_flag(handle, real_name, flag):
    """A card carries a flag or it does not ship, and the flag is never guessed."""
    hit = [p for p in _roster() if p["handle"].lower() == handle]
    assert hit, f"{handle} is not in the roster"
    person = hit[0]
    assert person["real_name"] == real_name
    assert person["flag"] == flag and person["flag_verified"] is True
    assert person.get("flag_source"), "a verified flag has to say where it came from"


def test_sliggy_is_connor_blomfield_not_leo_faria():
    """finder.queries_for searches Flickr for the real name, so this field fetches the photos.

    Carried as "Leo Faria" — Riot's VALORANT esports head — the desk searched for him and filed
    his photographs under Sliggy. Two of them reached cards.
    """
    hit = [p for p in _roster() if p["handle"].lower() == "sliggy"]
    assert hit and hit[0]["real_name"] == "Connor Blomfield"
    assert "leo faria" not in hit[0]["real_name"].lower()


def test_yay_needs_name_grammar_because_it_is_also_a_cheer():
    """Without this every "yay we won" in a transcript becomes Jaccob Whiteaker."""
    from editorial import HANDLES_THAT_ARE_WORDS
    assert "yay" in HANDLES_THAT_ARE_WORDS
