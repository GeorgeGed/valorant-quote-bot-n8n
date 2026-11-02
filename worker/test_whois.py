"""Two of sixteen photographs filed under Sliggy were other people.

George, 28 October 2026, on a deck of twenty-two: "sliggy images being replaced by leo faria". The
caption rails could not catch it — Riot's caption DID name Sliggy, which is exactly how the photos
got there. These tests pin the identity check that does, and the two cases that must never regress:
a real photo of the right person at a bad angle is still the right person, and the gate stays quiet
when it has nothing to judge against.
"""

from pathlib import Path

import pytest

from hermes_images import whois

CARDS = Path.home() / "vqd-images" / "cards"
REFS = Path("/private/tmp/claude-501/-Users-georgegeddes/"
            "b5c35249-eb18-4865-ac1d-80b1171b1756/scratchpad/sliggy")

# Measured 28 October against Sliggy's three Liquipedia portraits. The two wrong photographs sit at
# 0.262 and 0.296; the fourteen real ones run 0.457 to 0.816. ACCEPT is 0.40, in the gap.
WRONG = ["Sliggy_54145738417.jpg", "Sliggy_55345654127.jpg"]
RIGHT = ["Sliggy_51733468727.jpg", "Sliggy_51733535612.jpg", "Sliggy_51734920299.jpg",
         "Sliggy_51739211687.jpg", "Sliggy_51740672119.jpg", "Sliggy_55324886046.jpg",
         "Sliggy_55327129384.jpg", "Sliggy_55332534566.jpg", "Sliggy_55337654499.jpg",
         "Sliggy_55337672443.jpg", "Sliggy_55348426308.jpg", "Sliggy_55348700443.jpg",
         "Sliggy_55348752550.jpg", "Sliggy_55348905875.jpg"]


def _refs():
    if not whois.available():
        pytest.skip("face recogniser or model not installed on this machine")
    paths = sorted(REFS.glob("*.jp*"))
    if not paths:
        pytest.skip("Sliggy reference portraits not on this machine")
    got = whois.reference(paths)
    if len(got) < 2:
        pytest.skip("not enough reference faces")
    return got


@pytest.mark.parametrize("name", WRONG)
def test_the_wrong_man_is_refused(name):
    path = CARDS / name
    if not path.is_file():
        pytest.skip(f"{name} not on this machine")
    said = whois.verdict(path, _refs())
    assert said is not None, "a photo with a face in it must get a verdict"
    assert not said.same, f"{name} scored {said.score:+.3f} and would have gone out as Sliggy"
    assert said.score < whois.ACCEPT


@pytest.mark.parametrize("name", RIGHT)
def test_every_real_photo_survives(name):
    """The gate's whole risk is throwing away good photographs, so all fourteen are pinned."""
    path = CARDS / name
    if not path.is_file():
        pytest.skip(f"{name} not on this machine")
    said = whois.verdict(path, _refs())
    assert said is not None and said.same, \
        f"{name} is really Sliggy but scored {said.score if said else 0:+.3f}"


def test_no_references_means_no_opinion():
    """Someone the wiki has never photographed goes through exactly as before."""
    path = CARDS / RIGHT[0]
    if not path.is_file():
        pytest.skip("no card photos on this machine")
    assert whois.verdict(path, []) is None


def test_a_frame_with_no_face_gets_no_verdict(tmp_path):
    """Not-looked-at and refused are different answers, and the caller treats them differently."""
    blank = tmp_path / "blank.jpg"
    from PIL import Image
    Image.new("RGB", (400, 400), "white").save(blank)
    assert whois.verdict(blank, _refs()) is None


def test_the_gap_between_right_and_wrong_is_real():
    """If the two groups ever overlap, the threshold is a coin toss and must be re-measured."""
    refs = _refs()
    def score(name):
        p = CARDS / name
        if not p.is_file():
            return None
        v = whois.verdict(p, refs)
        return v.score if v else None
    wrong = [s for s in (score(n) for n in WRONG) if s is not None]
    right = [s for s in (score(n) for n in RIGHT) if s is not None]
    if not wrong or not right:
        pytest.skip("card photos not on this machine")
    assert max(wrong) < min(right), \
        f"worst real photo {min(right):+.3f} is below best wrong one {max(wrong):+.3f}"
    assert max(wrong) < whois.ACCEPT <= min(right)
