"""Riot write captions in three shapes, and only one was being read.

A photo whose caption names nobody is not a group shot — it is a photo whose
cast list lives in the tags. Treating it as a group cost ardiis every usable
photo he has (80 group, 0 solo, no card image at all).

The rule that must not break: an unproven solo claim never promotes a photo.
Where the evidence is absent or ambiguous, the answer is False.
"""

from __future__ import annotations

import pytest

from hermes_images.captions import (
    is_solo,
    people_in_caption,
    set_tag_roster,
    solo_by_tags,
)

ARDIIS = {"handle": "ardiis", "real_name": "Ardis Svarenieks"}
FNS = {"handle": "FNS", "real_name": "Pujan Mehta"}
ZELLSIS = {"handle": "Zellsis", "real_name": "Jordan Montemurro"}


def photo(description="", tags="", title=""):
    return {"id": "1", "title": title, "tags": tags,
            "description": {"_content": description}}


@pytest.fixture(autouse=True)
def roster():
    set_tag_roster(["ardiis", "FNS", "Zellsis", "Demon1", "jawgemo", "Chronicle",
                    "Derke", "Boaster", "leaf", "valyn"])
    yield
    set_tag_roster([])


# ---------------------------------------------------------------- cast lists

def test_cast_list_caption_still_parses():
    people = people_in_caption(
        "G2 Esports jawgemo, Elisabeth and ENVY Demon1 at VCT Americas 2026 "
        "(Photo by Stefan Wisnoski/Riot Games)")
    assert people == ["G2 Esports jawgemo", "Elisabeth", "ENVY Demon1"]


def test_location_prefix_is_not_mistaken_for_a_person():
    """'TORONTO, CANADA - JUNE 22: Esports costreamer FNS' is one person.

    Parsed naively it becomes two 'people', neither of which is FNS, so a
    genuine solo portrait was being filed as a group shot.
    """
    caption = ("TORONTO, CANADA - JUNE 22: Esports costreamer FNS at the VALORANT "
               "Masters Toronto (Photo by Colin Young-Wolff/Riot Games)")
    assert people_in_caption(caption) == ["FNS"]
    assert is_solo(photo(description=caption), FNS)


def test_role_words_are_stripped_from_a_name():
    assert people_in_caption("Esports costreamer FNS at VCT 2026") == ["FNS"]


def test_solo_from_a_cast_list_of_one():
    assert is_solo(photo(description="Cloud9 Zellsis at VCT Americas 2026"), ZELLSIS)


def test_two_people_in_the_cast_is_not_solo():
    assert not is_solo(
        photo(description="G2 jawgemo and ENVY Demon1 at VCT Americas 2026"), ZELLSIS)


# --------------------------------------------------------------------- tags

BERLIN = ("Berlin, Germany - July 15 --- during the 2024 VCT EMEA 2024 STAGE 2 "
          "Playoffs Day 1 at the Riot Games Arena on July 15 2024 in Berlin, "
          "Germany. (Photo by Riot Games)")


def test_caption_with_no_cast_list_returns_no_people():
    assert people_in_caption(BERLIN) == []


def test_tags_supply_the_cast_when_the_caption_does_not():
    """One roster handle in the tags, and it is the subject -> solo."""
    assert is_solo(
        photo(description=BERLIN,
              tags="red esports valorant vctemea berlin emea ardiis team vitality"),
        ARDIIS)


def test_two_tagged_players_is_not_solo():
    assert not is_solo(
        photo(description=BERLIN, tags="valorant emea ardiis Chronicle vitality"),
        ARDIIS)


def test_tagged_with_someone_else_is_not_solo_for_this_person():
    assert not is_solo(photo(description=BERLIN, tags="valorant emea Derke"), ARDIIS)


def test_no_tags_and_no_caption_is_not_solo():
    """No evidence means no promotion — never guess a photo is a portrait."""
    assert not is_solo(photo(description=BERLIN, tags=""), ARDIIS)


def test_without_a_roster_index_tags_prove_nothing():
    set_tag_roster([])
    assert not solo_by_tags(photo(tags="valorant emea ardiis"), ARDIIS)


def test_handle_inside_another_word_is_not_a_tag_match():
    """'leaf' must not match inside 'leafy', and short words are excluded."""
    set_tag_roster(["leaf"])
    assert not solo_by_tags(photo(tags="valorant leafy green"),
                            {"handle": "leaf", "real_name": "Nathan Orf"})
    assert solo_by_tags(photo(tags="valorant leaf americas"),
                        {"handle": "leaf", "real_name": "Nathan Orf"})


# Riot changed the caption shape at Champions Shanghai: the cast, then what they are
# doing, then the venue — so " at " no longer introduces the event. Nothing cut the
# prose off and the comma split turned one player into three names, which reads as a
# group shot; a wide onstage frame cannot crop to 5:7, so every photo Riot published
# at Champions was refused. All sixteen streamers on George's deck of 28 September
# 2026 reported "0 unused speaker shoot(s) left" on the same day.
CHAMPIONS_SHANGHAI = ("stax of T1 reacts onstage during VALORANT Champions Shanghai Group Stage "
                      "Day 4 at Jing’an Sports Center on September 27, 2026 in Shanghai, China "
                      "(Photo by Colin Young-Wolff/Riot Games)")


def test_the_champions_shanghai_caption_names_one_player():
    assert people_in_caption(CHAMPIONS_SHANGHAI) == ["stax of T1"]


def test_a_getty_dateline_without_a_date_is_still_stripped():
    """Champions Paris: "PARIS, FRANCE - Alfajer of Fnatic is seen on stage during ..."."""
    assert people_in_caption(
        "PARIS, FRANCE - Alfajer of Fnatic is seen on stage during VALORANT Champions Paris"
    ) == ["Alfajer of Fnatic"]


def test_two_players_in_one_frame_are_still_two():
    assert len(people_in_caption(
        "Meteor (L) of T1 and bang of 100 Thieves are seen during VALORANT Champions")) == 2
    assert len(people_in_caption(
        "Boaster and Shake of Fnatic are seen onstage during VALORANT Champions")) == 2
    assert len(people_in_caption(
        "G2 Esports jawgemo, Elisabeth and ENVY Demon1 at VCT Americas 2026")) == 3
