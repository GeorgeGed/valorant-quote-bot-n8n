"""Which size to download — the decision that caused the HTTP 429s.

The module fetched `url_o`, Riot's original: 5000-7000px and 5-8 MB, for a
card that ends up 976x1366. On a 140-image run that is ~1 GB of downloads for
~80 MB of useful pixels, and Flickr's rate limit refused the rest: a batch
would complete two thirds of the way and then fail every remaining download
with 429, which looked exactly like "this player has no photos".

The threshold is not arbitrary and must not be nudged casually — see
test_1366_is_not_missed_by_34_pixels.
"""

from __future__ import annotations

import pytest

from hermes_images.flickr import MIN_USEFUL_HEIGHT, choose_size

# The shape Riot actually serve for a landscape match photo.
RIOT_LANDSCAPE = {
    "url_m": "m.jpg", "height_m": 333,
    "url_c": "c.jpg", "height_c": 534,
    "url_l": "l.jpg", "height_l": 683,
    "url_h": "h.jpg", "height_h": 1067,
    "url_k": "k.jpg", "height_k": 1366,
    "url_o": "o.jpg", "height_o": 5464,
}


def test_prefers_a_smaller_size_over_the_original():
    url, label = choose_size(RIOT_LANDSCAPE)
    assert label == "k"
    assert url == "k.jpg"


def test_never_downloads_the_original_when_k_will_do():
    """The original is 4x the file for pixels the card throws away."""
    _, label = choose_size(RIOT_LANDSCAPE)
    assert label != "o"


def test_1366_is_not_missed_by_34_pixels():
    """The threshold must sit BELOW Riot's 'k' height.

    A limit of 1400 misses 1366 by 34 pixels and falls through to the 5464px
    original — measured: 254 of 332 photos took the original that way, and
    the saving went from 91% to 17%. This test pins the relationship rather
    than the number, so raising the constant fails here first.
    """
    assert MIN_USEFUL_HEIGHT <= 1366, (
        "threshold is above Riot's 'k' size — every photo will fetch the "
        "multi-megabyte original instead")


def test_takes_the_largest_when_everything_is_small():
    """A slightly soft card beats no card."""
    tiny = {"url_m": "m.jpg", "height_m": 333, "url_c": "c.jpg", "height_c": 534}
    url, label = choose_size(tiny)
    assert label == "c"
    assert url == "c.jpg"


def test_original_is_used_when_it_is_the_only_size():
    only = {"url_o": "o.jpg", "height_o": 4000}
    url, label = choose_size(only)
    assert label == "o"


def test_no_sizes_at_all_returns_empty():
    assert choose_size({"id": "1"}) == ("", "")


def test_missing_height_metadata_does_not_pick_a_blind_size():
    """A size with no height is unknown, not small. It must not win by default."""
    unknown = {"url_m": "m.jpg", "url_k": "k.jpg", "height_k": 1366}
    url, label = choose_size(unknown)
    assert label == "k"


def test_explicit_minimum_is_respected():
    url, label = choose_size(RIOT_LANDSCAPE, min_height=2000)
    assert label == "o"          # only the original clears 2000px


@pytest.mark.parametrize("height,expected", [
    (300, "m"), (600, "l"), (700, "h"), (1100, "k"), (1400, "o"),
])
def test_picks_the_first_size_that_clears_the_bar(height, expected):
    url, label = choose_size(RIOT_LANDSCAPE, min_height=height)
    assert label == expected
