"""24 September deck: twelve curry cards carried a photo of somebody else.

Riot's caption read 'Co-streamer "Curry" speaks during Week 1 of VCT Americas
Stage 1' and named nobody else. The frame held two people — host Smix on the
left, curry on the right — and crop.py, which places the card by edge detail,
took the left half. Every identity rule the deck owns passed: the caption names
one person, the tags name nobody, and curry is a co-streamer.

So a caption that names one person is no longer proof that one person is in the
picture. The frames are looked at.

30 September deck: the same failure class with the opposite trigger. Flickr photo
55560846749, captioned "Asuna of 100 Thieves arrives to compete during VALORANT
Champions Shanghai Group Stage Day 6" and tagged `asuna` + `100thieves`, is a
photo of Jamppi of Team Vitality with his back to the camera, arms up to a
Vitality crowd. Asuna is not in it. The two-faces rail passed it, because the
only thing in the frame in focus that YuNet would call a face was a camera rig on
the desk. Zero real faces, not two.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_images import faces  # noqa: E402
from hermes_images.crop import EYE_LINE, crop_to_card  # noqa: E402


def face(x, y, w, h, score=0.9, eyes_y=None, sharpness=1000.0):
    return faces.Face(x=x, y=y, w=w, h=h, score=score,
                      eyes_y=y + h * 0.4 if eyes_y is None else eyes_y,
                      sharpness=sharpness)


# -- the policy -----------------------------------------------------------

def test_two_people_side_by_side_is_not_a_portrait():
    """The curry frames: 126 and 119 wide, 1310 and 1271 sharp. Either could be him."""
    assert faces.crowded([face(381, 87, 126, 148, sharpness=1310),
                          face(84, 163, 119, 144, sharpness=1271)])


def test_a_teammate_out_of_focus_is_not_a_second_subject():
    """'FNS of NRG competes' — teammates at the next station, at a fortieth of his focus."""
    fns = face(300, 120, 190, 230, sharpness=2195)
    assert not faces.crowded([fns, face(60, 140, 139, 170, sharpness=58)])
    assert faces.primary([fns, face(60, 140, 139, 170, sharpness=58)]) is fns


def test_the_player_being_interviewed_wins_over_the_interviewer():
    """johnqt answering a question: her head is wider, nearer and blurred."""
    interviewer = face(40, 200, 200, 240, sharpness=273)
    johnqt = face(360, 60, 190, 230, sharpness=1645)
    assert not faces.crowded([interviewer, johnqt])
    assert faces.subject([interviewer, johnqt]) is johnqt


def test_one_face_is_a_portrait():
    assert not faces.crowded([face(268, 49, 99, 150)])


def test_a_face_in_the_crowd_does_not_lose_the_photo():
    """A head in the stands behind a player is not a second subject."""
    assert not faces.crowded([face(300, 100, 200, 240), face(40, 30, 55, 60)])


def test_nothing_looked_at_is_not_a_rejection():
    """detect() returns None when OpenCV is missing: keep the old behaviour."""
    assert not faces.crowded(None)
    assert not faces.crowded([])
    assert faces.primary(None) is None


def test_the_subject_is_the_biggest_face_when_there_is_only_one_subject():
    small = face(40, 30, 55, 60)
    big = face(300, 100, 200, 240)
    assert faces.primary([big, small]) is big
    assert faces.primary([big, face(60, 80, 190, 230)]) is None, "a two-shot has no single subject"


def test_the_model_ships_with_the_module():
    """A missing asset would turn the check off everywhere, quietly."""
    assert faces.MODEL.exists(), f"{faces.MODEL.name} is not in assets/"


# -- the crop -------------------------------------------------------------

def _frame(w, h, box, colour=(220, 30, 30)):
    image = Image.new("RGB", (w, h), (10, 10, 10))
    image.paste(Image.new("RGB", (box[2], box[3]), colour), (box[0], box[1]))
    return image


def _mean_of_colour(image, colour=(220, 30, 30)):
    px = image.load()
    xs, ys = [], []
    for y in range(0, image.height, 4):
        for x in range(0, image.width, 4):
            r, g, b = px[x, y]
            if abs(r - colour[0]) < 40 and abs(g - colour[1]) < 40 and abs(b - colour[2]) < 40:
                xs.append(x)
                ys.append(y)
    assert xs, "the marked face is not in the crop at all"
    return sum(xs) / len(xs), sum(ys) / len(ys)


def test_the_crop_sits_on_the_face_not_on_the_busiest_columns(tmp_path):
    src, dest = tmp_path / "in.jpg", tmp_path / "out.jpg"
    _frame(1400, 900, (940, 300, 120, 150)).save(src, "JPEG", quality=95)
    crop_to_card(src, dest, face=face(940, 300, 120, 150))
    with Image.open(dest) as out:
        mean_x, _ = _mean_of_colour(out)
        assert abs(mean_x - out.width / 2) < out.width * 0.06


def test_a_portrait_puts_the_eyes_a_third_of_the_way_down(tmp_path):
    src, dest = tmp_path / "in.jpg", tmp_path / "out.jpg"
    _frame(900, 1600, (400, 640, 120, 150)).save(src, "JPEG", quality=95)
    crop_to_card(src, dest, face=face(400, 640, 120, 150, eyes_y=715))
    with Image.open(dest) as out:
        _, mean_y = _mean_of_colour(out)
        assert abs(mean_y - out.height * EYE_LINE) < out.height * 0.06


def test_a_group_card_still_frames_the_group(tmp_path):
    """group=True keeps the old centre-of-the-line-up crop."""
    src, dest = tmp_path / "in.jpg", tmp_path / "out.jpg"
    _frame(1400, 900, (940, 300, 120, 150)).save(src, "JPEG", quality=95)
    size = crop_to_card(src, dest, group=True, face=face(940, 300, 120, 150))
    assert round(size[0] / size[1], 2) == round(5 / 7, 2)


# -- the finder -----------------------------------------------------------

class _StubFlickr:
    """Writes a real file so the crop has something to open."""

    def __init__(self, frame):
        self.frame = frame

    def download(self, photo, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.frame.save(dest, "JPEG", quality=90)
        return True

    def licences(self):
        return {"0": ("All Rights Reserved", "")}


def _finder(tmp_path, frame):
    from hermes_images.finder import ImageFinder

    found = ImageFinder("key", {"teams": {}, "players": [
        {"handle": "curry", "real_name": "Rahul Nemani", "team": "", "region": "americas"}]},
        {"stars": {}}, workdir=tmp_path)
    found.flickr = _StubFlickr(frame)
    return found


def _entry(pid="53639138369"):
    return {"account": "americas", "matched_on": "caption names curry",
            "photo": {"id": pid, "owner": "riot", "license": "0",
                      "description": {"_content": 'Co-streamer "Curry" speaks during Week 1 of '
                                                  'VCT Americas Stage 1 on April 7, 2024.'}}}


def test_the_two_shot_never_becomes_a_card(tmp_path, monkeypatch):
    found = _finder(tmp_path, _frame(1400, 900, (940, 300, 120, 150)))
    monkeypatch.setattr(faces, "detect",
                        lambda path: [face(940, 300, 126, 148), face(180, 320, 119, 144)])
    assert found._materialise(_entry(), "curry", solo=True) is None
    assert "faces" in found.last_failure


def test_a_portrait_still_becomes_a_card(tmp_path, monkeypatch):
    found = _finder(tmp_path, _frame(1400, 900, (940, 300, 120, 150)))
    monkeypatch.setattr(faces, "detect", lambda path: [face(940, 300, 126, 148)])
    image = found._materialise(_entry(), "curry", solo=True)
    assert image is not None and image.path.exists()


# -- no face at all -------------------------------------------------------
#
# Flickr 55560846749, straight from the detector on the 2047x1418 original, in
# the order detect() returns them (biggest area first). Five blurred heads in
# the stands and a camera rig on the desk behind Jamppi's chair. Pinned: if the
# geometry here stops matching what YuNet gives, the numbers below are what the
# rail was tuned against, and the rail is what stops this frame shipping.

JAMPPI_CROWD = [
    face(1166, 89, 113, 138, score=0.753, eyes_y=132, sharpness=13.9),   # widest: a head in the stands
    face(1320, 912, 87, 112, score=0.672, eyes_y=953, sharpness=746.2),  # the camera rig
    face(929, 279, 60, 83, score=0.723, eyes_y=310, sharpness=10.2),
    face(1167, 344, 58, 78, score=0.647, eyes_y=365, sharpness=3.8),
    face(456, 655, 58, 75, score=0.632, eyes_y=682, sharpness=5.8),
    face(221, 681, 56, 71, score=0.633, eyes_y=703, sharpness=7.7),
]


def test_a_frame_with_nobody_facing_the_camera_is_not_a_portrait():
    """Jamppi's back to the lens: every real face is a smear, so nothing is the subject."""
    assert faces.faceless(JAMPPI_CROWD)


def test_the_two_faces_rail_alone_never_caught_this_one():
    """Why a second rail was needed: one sharp detection made the rest look out of focus."""
    assert not faces.crowded(JAMPPI_CROWD), "this is the hole the new rail fills"
    assert faces.subject(JAMPPI_CROWD).sharpness == 746.2, "the rig still wins on sharpness"


def test_the_crop_is_not_handed_the_camera_rig():
    """primary() is what crop_to_card centres on. A lens is not a face."""
    assert faces.primary(JAMPPI_CROWD) is None


def test_a_blurred_crowd_behind_a_sharp_player_is_still_a_portrait():
    """The rail is about the widest face, not about crowds: a player in focus keeps his card."""
    player = face(300, 120, 190, 230, sharpness=2195)
    assert not faces.faceless([player] + JAMPPI_CROWD[2:])
    assert faces.primary([player] + JAMPPI_CROWD[2:]) is player


def test_the_interviewer_frame_survives_the_new_rail():
    """subject() may still pick a smaller, sharper face — while the widest is in focus."""
    interviewer = face(40, 200, 200, 240, sharpness=273)
    johnqt = face(360, 60, 190, 230, sharpness=1645)
    assert not faces.faceless([interviewer, johnqt])
    assert faces.primary([interviewer, johnqt]) is johnqt


def test_the_floor_keeps_its_headroom_over_the_softest_real_face():
    """Flickr 55123474890: the blurriest frame in the library that is still a real face.

    Its widest detection scores 30.9 — the lowest of the 520 library photos that
    have a subject. The Jamppi crowd's widest scores 13.9. BLUR_FLOOR sits
    between them, and raising it past ~31 starts costing real cards.
    """
    assert faces.BLUR_FLOOR < 30.9, "the floor has been raised over a real portrait"
    assert faces.BLUR_FLOOR > 13.9, "the floor no longer catches the Jamppi frame"
    assert not faces.faceless([face(40, 30, 45, 62, sharpness=30.9)])


def test_nothing_looked_at_is_still_not_a_rejection():
    """None is "no OpenCV" and [] is "found nothing" — 22 library cards crop by edge energy."""
    assert not faces.faceless(None)
    assert not faces.faceless([])


def _asuna_entry():
    return {"account": "riot", "matched_on": "caption names asuna",
            "photo": {"id": "55560846749", "owner": "192820496@N05", "license": "0",
                      "description": {"_content": "Asuna of 100 Thieves arrives to compete during "
                                                  "VALORANT Champions Shanghai Group Stage Day 6."}}}


def test_the_faceless_frame_never_becomes_a_card(tmp_path, monkeypatch):
    found = _finder(tmp_path, _frame(2047, 1418, (1320, 912, 87, 112)))
    monkeypatch.setattr(faces, "detect", lambda path: list(JAMPPI_CROWD))
    assert found._materialise(_asuna_entry(), "Asuna", solo=True) is None
    assert "focus" in found.last_failure, found.last_failure
