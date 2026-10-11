"""A determiner in front means the word is ordinary English.

    "I should have been the best player in the world. My Life is more
     valuable, but I went first because I'm not going to play."

The transcript says "my life". There is a player whose handle is Life, and
apply_casing rewrote the ordinary noun into a name — the same failure as the
player called Feels, which the editor caught in an earlier deck.

The existing guard was right in principle: a handle that is also an English
word is only cased where the quote uses it LIKE a name, judged by what
follows it ("Life is", "Life played", "Life's"). But "my life is more
valuable" satisfies that test, because the verb is still there.

What settles it is what comes BEFORE. Nobody writes "my Aspas" or "the TenZ".
A possessive or article in front means the word is ordinary English whatever
the roster says, and no name pattern after it should override that.

The card itself was also wrong for a second reason worth recording: the
surrounding transcript is "4v5", "he spin, he wins", "so dead" — mid-match
commentary, not a take.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from editorial import apply_casing, find_person  # noqa: E402


@pytest.mark.parametrize("handle", ["life", "feels", "buzz", "less", "boo"])
def test_the_collision_is_real(handle):
    """These are all genuine roster handles that are also English words."""
    assert find_person(handle) is not None, \
        f"{handle} is not in the roster — this test guards nothing"


# ----------------------------------------------- ordinary words stay ordinary

ORDINARY = [
    pytest.param("my life is more valuable", "life",
                 id="my-life-THE-REGRESSION"),
    pytest.param("his buzz around the scene is deserved", "buzz",
                 id="his-buzz"),
    pytest.param("the life of a pro player is brutal", "life",
                 id="the-life"),
    pytest.param("that feels is genuinely bad", "feels",
                 id="that-feels"),
    pytest.param("every round feels the same", "feels",
                 id="every-feels"),
    pytest.param("our life is on the line here", "life",
                 id="our-life"),
]


@pytest.mark.parametrize("text,word", ORDINARY)
def test_a_determiner_keeps_the_word_lowercase(text, word):
    out = apply_casing(text)
    assert word in out.lower()
    # The word must not appear capitalised mid-sentence.
    mid = out.split(None, 1)[1] if " " in out else out
    assert word.capitalize() not in mid, \
        f"capitalised an ordinary word into the player {word.capitalize()}"


# ------------------------------------------------- real players keep casing

PLAYERS = [
    pytest.param("Life is the best player on that roster", "Life",
                 id="Life-as-subject"),
    pytest.param("Feels is playing well for KRU", "Feels",
                 id="Feels-as-subject"),
    pytest.param("BuZz is a six-time Champs player", "BuZz",
                 id="BuZz-as-subject"),
]


@pytest.mark.parametrize("text,handle", PLAYERS)
def test_a_real_player_is_still_cased(text, handle):
    out = apply_casing(text)
    assert handle in out, f"lost the player name {handle}"


def test_the_fix_is_about_position_not_the_word():
    """Same word, both readings, one sentence each — both must be right."""
    ordinary = apply_casing("my life is more valuable")
    player = apply_casing("Life is more valuable to that team")
    assert "my life" in ordinary.lower() and "My Life" not in ordinary
    assert "Life is" in player


# ------------------------------------------------- the whole colliding corpus


def test_no_roster_handle_hijacks_plain_english():
    """A sweep, instead of finding these one deck at a time.

    Life, Feels and HomE were each found by reading a shipped card. There are
    770 roster handles that are also English words, so waiting for the next
    one to surface is not a strategy.

    The three permitted exceptions are TEAM names (Levi/Leviathan -> Leviatán,
    Liquid -> Team Liquid), where casing an org is the intended behaviour.
    """
    from editorial import _handles_that_are_words

    team_words = {"levi", "leviathan", "liquid"}
    frames = ["I went {w} yesterday", "we need to {w} now", "the {w} was bad",
              "it {w} like that", "go {w} and rest", "he can {w} it",
              "that was {w} honestly", "they {w} every game"]

    offenders = []
    for word in sorted(_handles_that_are_words()):
        if word in team_words:
            continue
        for frame in frames:
            sentence = frame.format(w=word)
            out = apply_casing(sentence)
            mid = out.split(None, 1)[1] if " " in out else out
            for variant in {word.capitalize(), word.upper()} - {word}:
                if variant in mid:
                    offenders.append(f"{word}: {sentence!r} -> {out!r}")
                    break
            else:
                continue
            break

    assert not offenders, (
        f"{len(offenders)} handles hijack ordinary English:\n" +
        "\n".join(offenders[:15]))


def test_casing_is_fast_enough_for_a_deck():
    """apply_casing ran 3,732 roster regexes per call — 331 ms each.

    That is minutes across a deck and the hottest path in the pipeline. It now
    tokenises the text first and only considers handles actually present.
    """
    import time

    apply_casing("warm the caches")
    started = time.monotonic()
    for _ in range(20):
        apply_casing("I think the meta is fine right now")
    per_call_ms = (time.monotonic() - started) / 20 * 1000
    assert per_call_ms < 25, f"{per_call_ms:.0f} ms per call is too slow"
