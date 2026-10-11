"""Photos must show the player as they are now, not as they were.

The deck served Zellsis in 2024 Sentinels kit while photos of him on C9 from
three weeks earlier sat unused. Flickr returns search results in its own
order, and Rotation.pick trusts whatever order it is handed — nothing sorted
by date, so "first result" meant "whatever Flickr felt like".

Rosters turn over every off-season. A quote card that shows a player in an old
team's colours is wrong in the way a reader notices immediately.

Team photos had the opposite bug: they DID sort by upload date, but only as
the third key, behind star ranking — so a 2024 photo of a well-known name beat
a current photo of a squad-mate.
"""

from __future__ import annotations

import datetime

import pytest

from hermes_images.finder import newest_first, photo_date, photo_era


def entry(stamp, pid="1"):
    return {"id": pid, "photo": {"dateupload": stamp}}


NOW = int(datetime.datetime(2026, 8, 20).timestamp())
LAST_YEAR = int(datetime.datetime(2025, 9, 10).timestamp())
TWO_YEARS = int(datetime.datetime(2024, 8, 23).timestamp())


def test_newest_photo_comes_first():
    ordered = newest_first([entry(TWO_YEARS, "old"), entry(NOW, "new"),
                            entry(LAST_YEAR, "mid")])
    assert [e["id"] for e in ordered] == ["new", "mid", "old"]


def test_the_zellsis_case():
    """The exact failure: a 2024 photo outranking a 2026 one."""
    ordered = newest_first([entry(TWO_YEARS, "sentinels-kit"),
                            entry(NOW, "c9-kit")])
    assert ordered[0]["id"] == "c9-kit"


def test_photos_without_a_date_sort_last_but_do_not_crash():
    ordered = newest_first([{"id": "undated", "photo": {}}, entry(NOW, "dated")])
    assert ordered[0]["id"] == "dated"
    assert ordered[-1]["id"] == "undated"


@pytest.mark.parametrize("raw", [None, "", "not-a-number", {}])
def test_a_broken_timestamp_is_zero_not_an_exception(raw):
    assert photo_date({"photo": {"dateupload": raw}}) == 0


def test_a_string_timestamp_still_sorts():
    """Flickr returns dateupload as a string."""
    assert photo_date({"photo": {"dateupload": str(NOW)}}) == NOW


def test_era_is_the_year():
    assert photo_era(entry(NOW)) == 2026
    assert photo_era(entry(TWO_YEARS)) == 2024


def test_era_of_an_undated_photo_is_zero():
    assert photo_era({"photo": {}}) == 0


def test_same_era_photos_are_not_reordered_by_era():
    """Within one season the star ranking still decides, so era must tie."""
    a = int(datetime.datetime(2026, 8, 1).timestamp())
    b = int(datetime.datetime(2026, 8, 19).timestamp())
    assert photo_era(entry(a)) == photo_era(entry(b))


def test_an_empty_list_is_safe():
    assert newest_first([]) == []


def test_this_seasons_group_shot_beats_last_seasons_portrait():
    """Riot's older captions name one player and their newer ones do not, so putting
    every solo frame first sent a T1 card out in January 2025 kit while yesterday's
    Champions frames sat unused. George, 28 September 2026: "always rotate images and
    use modern/updated ones"."""
    from hermes_images.finder import modern_first
    old_portrait = {"id": "1", "photo": {"datetaken": "2025-01-18 12:00:00"}}
    new_group = {"id": "2", "photo": {"datetaken": "2026-09-27 12:00:00"}}
    assert [e["id"] for e in modern_first([old_portrait], [new_group])] == ["2", "1"]


def test_a_portrait_still_leads_inside_one_event():
    from hermes_images.finder import modern_first
    portrait = {"id": "1", "photo": {"datetaken": "2026-09-26 12:00:00"}}
    group = {"id": "2", "photo": {"datetaken": "2026-09-27 12:00:00"}}
    assert [e["id"] for e in modern_first([portrait], [group])] == ["1", "2"]
