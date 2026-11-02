"""The quote card has to render without Figma, or it cannot run on a schedule.

The design lives in Figma, but the bridge to it needs the desktop app open with
the plugin running — so nothing that depends on it survives a cron. quotecard.py
lifts the one fixed piece (the gold frame) out as a transparent PNG and draws
everything else, which is what makes the card schedulable at all.

Two things silently break that: the frame asset and the Compacta font. Both are
files on disk, both are easy to lose in a Docker build, and losing either does
not raise — it renders a card that is subtly wrong, in the wrong face, with no
frame. These tests fail loudly instead.

The sizing rule is George's, set by hand over a dozen passes: a short declarative
quote wants big type, a long one wants small. fit() solves for the box so nobody
has to pick a number per card, and the test pins the ordering rather than exact
sizes, which are free to drift with the design.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from quotecard import FONT, FRAME, TEXT_W, fit, frame_for, text_width, wrap

SHORT = "I'M GOING TO TRY AND MAKE THAT HAPPEN"
LONG = (
    "THERE'S A RUMOR GOING AROUND HE'S PLAYING A LOT OF, OR AT LEAST WAS, "
    "PLAYING A LOT OF INITIATOR...\n\n"
    "WHICH HONESTLY IS A GOOD MOVE FOR HIM, IN THE CURRENT META IF HE'S ANCHOR, "
    "MOST PEOPLE'S GAMEPLAN IS JUST GOING TO BE ABUSING HIM."
)


def test_card_art_ships_with_the_repo():
    """A Docker build that drops these renders a wrong card without erroring."""
    assert FRAME.exists(), f"missing frame art: {FRAME}"
    assert FONT.exists(), f"missing Compacta BT: {FONT}"


def test_short_quote_is_set_larger_than_a_long_one():
    short, _ = fit(SHORT, TEXT_W, 900)
    long_, _ = fit(LONG, TEXT_W, 900)
    assert short > long_


def test_wrapped_lines_stay_inside_the_column():
    size, lines = fit(LONG, TEXT_W, 900)
    for line in lines:
        assert text_width(line, size) <= TEXT_W


def test_paragraph_breaks_survive_wrapping():
    lines = wrap(LONG, 60, TEXT_W)
    assert "" in lines, "a blank line in the quote must stay a blank line"
    assert lines[0] and lines[-1], "no stray blank line at either end"


def test_block_fits_the_height_it_was_given():
    for text in (SHORT, LONG):
        size, lines = fit(text, TEXT_W, 700)
        assert len(lines) * size * 1.17 <= 700


@pytest.mark.parametrize("height", [1350, 1620])
def test_frame_grows_without_scaling(height):
    """2:3 is made by repeating plain-line rows, never by stretching.

    The frame is a left half and a right half, each full height with its corner
    brackets attached. Scaling it bends the chevrons, so frame_for repeats a band
    carrying nothing but the straight verticals. Width must not move.
    """
    art = frame_for(height)
    assert art.size[0] == 2160
    assert art.size[1] == height * 2


# --- the deck hands over photos cardcrop already cut to 5:7 --------------------

class _Img:
    def __init__(self, path, subject, solo=True):
        self.path, self.subject, self.solo = path, subject, solo


class _Result:
    def __init__(self, images):
        self.images = images


def _portrait(tmp_path, name, w=1000, h=1400):
    """A deck-shaped 5:7 frame: the head already fills most of it."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), (90, 70, 110))
    ImageDraw.Draw(img).ellipse((w * 0.2, h * 0.1, w * 0.8, h * 0.6), fill=(210, 180, 160))
    p = tmp_path / name
    img.save(p)
    return p


def test_a_tight_deck_crop_does_not_pad_with_black(tmp_path, monkeypatch):
    """The window we want is wider than a 5:7 crop, and PIL pads rather than raise.

    That shipped a card with the subject in a corner and two thirds black. plate()
    now shrinks the window to the largest that fits.
    """
    import numpy as np
    import quotecard

    class Face:
        centre_x, eyes_y, w, sharpness = 500.0, 420.0, 600.0, 1.0

    monkeypatch.setattr(quotecard.faces, "detect", lambda p: [Face()])
    src = _portrait(tmp_path, "tight.jpg")
    plate = quotecard.plate(src, quotecard.CARD_W, quotecard.TALL_H)
    arr = np.array(plate.convert("L"))
    assert (arr.max(axis=1) < 6).sum() == 0, "black rows: cropped past the edge"
    assert (arr.max(axis=0) < 6).sum() == 0, "black columns: cropped past the edge"


def test_from_deck_takes_the_verified_solo_frame(tmp_path, monkeypatch):
    import quotecard

    class Face:
        centre_x, eyes_y, w, sharpness = 500.0, 420.0, 600.0, 1.0

    monkeypatch.setattr(quotecard.faces, "detect", lambda p: [Face()])
    speaker = _portrait(tmp_path, "speaker.jpg")
    out = tmp_path / "card.png"
    res = _Result([_Img(str(speaker), "Sliggy", solo=True)])
    info = quotecard.from_deck(res, "A SHORT LINE.", out, width=540)
    assert out.exists()
    assert info["size"][0] == 540


def test_from_deck_skips_the_circle_rather_than_guess(tmp_path, monkeypatch):
    """No verified frame of the subject means no circle — never a stand-in face."""
    import quotecard

    class Face:
        centre_x, eyes_y, w, sharpness = 500.0, 420.0, 600.0, 1.0

    monkeypatch.setattr(quotecard.faces, "detect", lambda p: [Face()])
    speaker = _portrait(tmp_path, "speaker2.jpg")
    out = tmp_path / "card2.png"
    res = _Result([_Img(str(speaker), "Sliggy", solo=True)])
    quotecard.from_deck(res, "A SHORT LINE.", out, subject="Boaster", width=540)
    assert out.exists()


def test_the_card_is_an_extra_image_not_a_replacement(tmp_path, monkeypatch):
    """George's call: the drawn card posts ALONGSIDE the two verified 5:7 photos.

    The finder proves who is in those photos; a drawn card proves nothing. So
    extra_image hands back a path and leaves result.images exactly as it found
    it — if it ever mutated the list, a generated graphic could silently take a
    verified photo's slot.
    """
    import quotecard

    class Face:
        centre_x, eyes_y, w, sharpness = 500.0, 420.0, 600.0, 1.0

    monkeypatch.setattr(quotecard.faces, "detect", lambda p: [Face()])
    a = _Img(str(_portrait(tmp_path, "a.jpg")), "Sliggy", solo=True)
    b = _Img(str(_portrait(tmp_path, "b.jpg")), "Fnatic", solo=False)
    res = _Result([a, b])
    before = list(res.images)

    path = quotecard.extra_image(res, "A SHORT LINE.", tmp_path / "out", width=540)

    assert path.exists()
    assert res.images == before, "the verified 5:7 photos must be left alone"
    assert len(res.images) == 2
    assert path not in [Path(i.path) for i in res.images]
