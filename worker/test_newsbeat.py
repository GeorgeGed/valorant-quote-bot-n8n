"""The deck shipped a Hush gameplay mumble and dropped five quotes about a team falling apart.

George, 28 October 2026: "why are we missing content revolving around s0m and fns' stream team,
thats big news recently, same with the new agent ... ensure you on top of news".

Both are real and both are pinned here from the actual transcript (VOD 2912163957). The negatives
matter as much: a news bonus that fires on ordinary analysis is the flat ranking again, one storey
up, and every quote in the 28 October deck scored between 0.78 and 1.25 to begin with.
"""

import json

import pytest

import newsbeat
from collect_batches import names_someone

TOPICS = {"topics": [
    {"id": "hush", "label": "Hush", "terms": ["Hush"], "kind": "GAME_UPDATE", "source": "news-desk"},
    {"id": "chronicle", "label": "Chronicle", "terms": ["Chronicle"], "kind": "REPORT",
     "source": "news-desk"},
]}


@pytest.fixture()
def topics(tmp_path):
    path = tmp_path / "news-topics.json"
    path.write_text(json.dumps(TOPICS))
    return path


# Said by s0m on 27 October, in the VOD the deck took one card from.
STREAM_TEAM = [
    "We had plans for the stream team. Everyone agreed weeks beforehand. Everyone's down to practice.",
    "Why doesn't FNS want to stream? Isn't that the whole point of a stream team? But John also wants "
    "to take it somewhat seriously.",
    "But then when he said he can't play, I was like, alright, team's dead, bro. I already made a "
    "compromise.",
]

# Real quotes from the same deck that must stay ordinary: good cards, but not news.
NOT_NEWS = [
    "The higher ranks don't do this no more. They just run around. You guys walked up U Haul in a 3v3.",
    "You have to start with a base of defaults, so default A, default B.",
    "You need to have set strats ready with your team. So you have a base.",
    "I think the most important thing is intentionality.",
    "I don't think they have enough depth in comparison to America's teams.",
    "I'm going to give the credit more to 100 Thieves here than anything else.",
    "I also have a different definition of Super Team.",
]


@pytest.mark.parametrize("text", STREAM_TEAM)
def test_a_streamer_breaking_his_own_roster_news_is_news(text):
    found = newsbeat.own_news(text, "", names_someone=names_someone)
    assert found is not None, "this is the story the deck threw away"
    assert found.multiplier == newsbeat.OWN_NEWS_BONUS
    assert "NEWS" in found.warning()


@pytest.mark.parametrize("text", NOT_NEWS)
def test_ordinary_analysis_is_not_news(text):
    assert newsbeat.own_news(text, "", names_someone=names_someone) is None


def test_the_new_agent_is_news_because_the_desk_reported_it(topics):
    """Hush was said 58 times in one VOD and matched nothing, because nothing knew it had shipped."""
    found = newsbeat.live_topic("Hush is too strong bro, all the abilities are too good", path=topics)
    assert found is not None and found.label == "Hush"
    assert found.multiplier == newsbeat.LIVE_TOPIC_BONUS


def test_a_topic_matches_whole_words_only(topics):
    """'Hush' must not fire on 'hushed', and a term is never a substring of another word."""
    assert newsbeat.live_topic("the crowd hushed as they walked out", path=topics) is None


def test_reported_news_outranks_the_speakers_own_account(topics):
    """A quote that is both gets labelled with the story the desk is already covering."""
    text = "We had plans for the stream team with Chronicle but he can't play now"
    found = newsbeat.beat(text, "", names_someone=names_someone, path=topics)
    assert found is not None and found.label == "Chronicle"


def test_a_stale_topic_stops_being_news(tmp_path):
    """The file failing to refresh must decay to silence, not to boosting last month's story."""
    path = tmp_path / "news-topics.json"
    path.write_text(json.dumps({"topics": [
        {"id": "old", "label": "Old", "terms": ["Chronicle"], "added": "2020-01-01"}]}))
    assert newsbeat.live_topic("Chronicle is leaving", path=path) is None


def test_an_expired_topic_stops_being_news(tmp_path):
    path = tmp_path / "news-topics.json"
    path.write_text(json.dumps({"topics": [
        {"id": "old", "label": "Old", "terms": ["Chronicle"], "until": "2020-01-01"}]}))
    assert newsbeat.live_topic("Chronicle is leaving", path=path) is None


def test_a_missing_or_broken_file_is_not_an_error(tmp_path):
    assert newsbeat.live_topic("anything", path=tmp_path / "nope.json") is None
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    assert newsbeat.live_topic("anything", path=broken) is None


def test_the_bonus_is_big_enough_to_matter():
    """Against a 0.78-1.25 field, a polite nudge changes no order at all."""
    assert newsbeat.LIVE_TOPIC_BONUS >= 1.5
    assert newsbeat.OWN_NEWS_BONUS >= 1.5


def test_the_news_flag_reaches_the_card(topics, monkeypatch):
    """George asked to be shown it every time, not just to have the card rank higher."""
    monkeypatch.setenv(newsbeat.TOPICS_ENV, str(topics))
    found = newsbeat.beat("Hush is busted", "", names_someone=names_someone)
    assert found and found.warning().startswith("🔥 NEWS")


def test_a_refresh_without_the_database_leaves_the_file_alone(tmp_path, monkeypatch):
    """Running it with no credential must never blank the topics the deck ranks by.

    The first version wrote whatever it had regardless, so one run without DATABASE_URL replaced a
    good file with an empty one and the deck quietly stopped knowing what news was.
    """
    import subprocess
    import sys as _sys
    from pathlib import Path as _Path

    topics = tmp_path / "news-topics.json"
    before = json.dumps({"topics": [{"id": "x", "label": "X", "terms": ["X"]}]})
    topics.write_text(before)
    script = _Path(__file__).with_name("refresh_news_topics.py")
    env = {"PATH": "/usr/bin:/bin", "VQD_NEWS_TOPICS": str(topics), "HOME": str(tmp_path)}
    done = subprocess.run([_sys.executable, str(script)], capture_output=True, text=True, env=env)
    assert done.returncode == 1
    assert topics.read_text() == before, "the refresher emptied the topic file"


def test_a_real_name_counts_as_naming_someone():
    """The catalog held handles and aliases only, so a pro's real name named nobody.

    s0m talks about FNS as Pujan all night. Full names are distinctive enough to trust; bare first
    names are NOT added, because the roster's real names include Sean, Peter, Matthew and Jordan.
    """
    assert names_someone("Pujan Mehta wants to take it seriously")
    assert names_someone("Yassine Taoufik is streaming tonight")
    assert not names_someone("Sean said the team is done")
    assert not names_someone("I told Matthew about it")
