"""Two images for a speaker Riot never photographed.

sinatraa and Subroza are watchparty streamers who never played a pro match, so
the Riot archive has nothing of them — not a thin pool, nothing. Twelve of
sinatraa's cards came back with zero images and the two-image rule could not
be met from the speaker.

A card about G2 works with two G2 photos. The distinction that matters is
between "this person does not exist in the archive" and "this download was
throttled": the first needs a different second image, the second needs a retry.
"""

from __future__ import annotations

import pytest

from enrich_cards import speaker_has_no_photos, team_fallback_image


class FakeResult:
    def __init__(self, warnings):
        self.warnings = warnings


def test_absent_person_is_recognised():
    result = FakeResult(["no photo of sinatraa found on any account"])
    assert speaker_has_no_photos(result) is True


@pytest.mark.parametrize("warning", [
    "only 3 solo photos of FNS — pool is thin",
    "download failed: HTTP 429",
    "group shot used for Zellsis",
])
def test_a_thin_pool_or_a_throttle_is_not_an_absent_person(warning):
    """The fallback must not fire for problems a retry would fix.

    Swapping in team photos because a download was throttled would quietly
    replace a correct speaker image with a substitute.
    """
    assert speaker_has_no_photos(FakeResult([warning])) is False


def test_no_warnings_is_not_an_absent_person():
    assert speaker_has_no_photos(FakeResult([])) is False
    assert speaker_has_no_photos(FakeResult(None)) is False


class FakeFinder:
    def __init__(self, code="g2", images=("a", "b", "c")):
        self._code = code
        self._images = list(images)
        self.calls = 0

    def team_code(self, name):
        return self._code

    def _team_image(self, code, name):
        self.calls += 1
        return self._images.pop(0) if self._images else None


def test_team_fallback_returns_an_image():
    assert team_fallback_image(FakeFinder(), "G2 Esports") == "a"


def test_unknown_team_yields_nothing():
    assert team_fallback_image(FakeFinder(code=""), "Nobody FC") is None


def test_a_finder_that_raises_never_kills_the_batch():
    class Exploding(FakeFinder):
        def _team_image(self, code, name):
            raise RuntimeError("flickr is down")

    assert team_fallback_image(Exploding(), "G2 Esports") is None


def test_repeated_calls_return_distinct_photos():
    """Two images of the same team must not be the same photo twice."""
    finder = FakeFinder(images=("first", "second"))
    assert [team_fallback_image(finder, "G2") for _ in range(2)] == ["first", "second"]


def test_exhausted_pool_stops_rather_than_looping():
    finder = FakeFinder(images=("only-one",))
    got = [team_fallback_image(finder, "G2") for _ in range(3)]
    assert got == ["only-one", None, None]
