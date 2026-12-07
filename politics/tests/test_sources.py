"""Feeds are parsed from fixtures, audio goes through the real ffmpeg, and the
network is faked: nothing here leaves the machine."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from politics import models, sources  # noqa: E402
from politics.models import Episode  # noqa: E402

RSS_HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>'
    "<title>Show</title>"
)
RSS_TAIL = "</channel></rss>"
YT_HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
    'xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">'
    "<title>The White House</title>"
)
YT_TAIL = "</feed>"


def rss_item(guid="g-1", title="An interview", date="Mon, 09 Nov 2026 08:22:10 +0100",
             url="https://cdn.example/a.mp3", duration="3256", extra=""):
    return (
        f"<item><title>{title}</title><guid>{guid}</guid><pubDate>{date}</pubDate>"
        f'<enclosure url="{url}" type="audio/mpeg"/>'
        f"<itunes:duration>{duration}</itunes:duration>"
        f"<link>https://show.example/ep</link>{extra}</item>"
    )


def rss(*items):
    return (RSS_HEAD + "".join(items) + RSS_TAIL).encode()


def yt_entry(video="abcDEF12345", title="President Trump Gaggles with Press",
             published="2026-11-09T19:03:19+00:00", kind="watch?v="):
    href = f"https://www.youtube.com/{kind}{video}"
    return (
        f'<entry><yt:videoId>{video}</yt:videoId><title>{title}</title>'
        f'<link rel="alternate" href="{href}"/><published>{published}</published>'
        "<media:group><media:description>The description</media:description></media:group>"
        "</entry>"
    )


FEED = {"id": "show", "show": "The Show", "kind": "rss", "lang": "en", "limit": 10,
        "url": "https://feed.example/rss"}
YT_FEED = {**FEED, "id": "yt", "kind": "youtube", "principal": "Donald Trump"}


class FakeResponse(io.BytesIO):
    def __init__(self, body=b"", headers=None):
        super().__init__(body)
        self.headers = headers or {}
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


@pytest.fixture
def net(monkeypatch):
    """Records each request and answers with whatever the test put in `body`."""

    class Net:
        body = b""
        headers: dict = {}
        requests: list = []

    Net.requests = []

    def urlopen(request, timeout=None):
        Net.requests.append(request)
        body = Net.body(request) if callable(Net.body) else Net.body
        return FakeResponse(body, Net.headers)

    monkeypatch.setattr(sources.urllib.request, "urlopen", urlopen)
    return Net


NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    """Fixtures carry fixed dates, so the age limit must not move under them."""
    monkeypatch.setattr(sources, "_now", lambda: NOW)
    monkeypatch.setattr(sources, "_FEED_RETRY_PAUSE_S", 0.0)


@pytest.fixture
def data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "DATA", tmp_path / "data")
    monkeypatch.setattr(sources, "MIN_SECONDS", 1)
    return tmp_path / "data"


@pytest.fixture
def clip(tmp_path) -> Path:
    """Four seconds of stereo 44.1 kHz m4a, the kind of thing a feed serves."""
    path = tmp_path / "clip.m4a"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         "sine=frequency=440:duration=4", "-ac", "2", "-ar", "44100", str(path)],
        check=True,
    )
    return path


def stream_of(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=codec_name,channels,sample_rate,bit_rate", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)["streams"][0]


# ---------------------------------------------------------------- RSS


def test_rss_fields(net):
    net.body = rss(rss_item(
        guid="abc", extra="<description>&lt;p&gt;A &amp;amp; B&lt;/p&gt;</description>"))
    ep = sources.fetch_feed(FEED)[0]
    assert ep.id == "show-" + hashlib.sha1(b"abc").hexdigest()[:10]
    assert (ep.feed, ep.show, ep.lang) == ("show", "The Show", "en")
    assert ep.title == "An interview"
    assert ep.published == "2026-11-09"
    assert ep.media_url == "https://cdn.example/a.mp3"
    assert ep.page_url == "https://show.example/ep"
    assert ep.seconds == 3256
    assert ep.description == "A & B"


@pytest.mark.parametrize("raw,seconds", [
    ("3256", 3256), ("50:16", 3016), ("01:05:50", 3950), ("", 0), ("soon", 0),
])
def test_duration_formats(raw, seconds):
    assert sources._duration_seconds(raw) == seconds


def test_guid_padding_does_not_change_the_id(net):
    # Call Me Back's guid arrives as <![CDATA[ uuid ]]> with spaces inside.
    net.body = rss(rss_item(guid="<![CDATA[ uuid-1 ]]>"))
    assert sources.fetch_feed(FEED)[0].id == "show-" + hashlib.sha1(b"uuid-1").hexdigest()[:10]


def test_id_is_stable_when_the_enclosure_token_rotates(net):
    # Le Grand Jury's enclosure path carries a token that changes per fetch.
    net.body = rss(rss_item(guid="x", url="https://cdn.example/file/AAA/x.mp3"))
    first = sources.fetch_feed(FEED)[0].id
    net.body = rss(rss_item(guid="x", url="https://cdn.example/file/BBB/x.mp3"))
    assert sources.fetch_feed(FEED)[0].id == first


def test_newest_first_across_timezones_and_limit(net):
    net.body = rss(
        rss_item(guid="old", date="Thu, 05 Nov 2026 12:00:00 +0000"),
        rss_item(guid="newest", date="Mon, 09 Nov 2026 00:30:00 -0500"),
        rss_item(guid="middle", date="Mon, 09 Nov 2026 02:00:00 +0100"),
        rss_item(guid="undated", date="not a date"),
    )
    got = sources.fetch_feed({**FEED, "limit": 3})
    digests = [hashlib.sha1(g.encode()).hexdigest()[:10] for g in ("newest", "middle", "old")]
    assert [ep.id for ep in got] == [f"show-{d}" for d in digests]


@pytest.mark.parametrize("title", [
    "[REDIFF] Une émission", "Rediffusion du jour", "Best of the week",
    "BEST-OF de l'été", "Most Replayed moments",
])
def test_rerun_titles_are_skipped(net, title):
    net.body = rss(rss_item(guid="r", title=title), rss_item(guid="keep"))
    assert [ep.title for ep in sources.fetch_feed(FEED)] == ["An interview"]


def test_short_items_and_declared_trailers_are_skipped(net):
    net.body = rss(
        rss_item(guid="clip", title="Clip", duration="02:59"),
        rss_item(guid="teaser", title="Teaser", extra="<itunes:episodeType>trailer</itunes:episodeType>"),
        rss_item(guid="edge", title="Edge", duration="03:00"),
        rss_item(guid="unknown", title="Unknown", duration=""),
    )
    assert {ep.title for ep in sources.fetch_feed(FEED)} == {"Edge", "Unknown"}


def test_skipped_items_do_not_consume_the_limit(net):
    net.body = rss(
        rss_item(guid="a", title="REDIFF one", date="Tue, 10 Nov 2026 12:00:00 +0000"),
        rss_item(guid="b", title="Real", date="Mon, 09 Nov 2026 12:00:00 +0000"),
    )
    assert [ep.title for ep in sources.fetch_feed({**FEED, "limit": 1})] == ["Real"]


def test_title_must_match(net):
    net.body = rss(rss_item(guid="a", title="Trump gaggle"), rss_item(guid="b", title="Other"))
    got = sources.fetch_feed({**FEED, "title_must_match": "gaggle"})
    assert [ep.title for ep in got] == ["Trump gaggle"]


def test_real_config_patterns_compile_with_flags_midway():
    # The wh-gaggle pattern has (?i) after the first alternative, an error on 3.11.
    feeds = {f["id"]: f for f in sources.load_feeds()}
    pattern = sources._title_filter(feeds["wh-gaggle"]["title_must_match"])
    assert pattern.search("PRESIDENT TRUMP GAGGLES WITH PRESS")
    assert pattern.search("trump gaggle")
    assert not pattern.search("President Trump Participates in Signing Time")
    assert not pattern.search("Vice President JD Vance Delivers Remarks")


def test_every_filtered_item_is_an_empty_list_not_an_error(net):
    net.body = rss(rss_item(guid="a", title="Other"))
    assert sources.fetch_feed({**FEED, "title_must_match": "gaggle"}) == []


# ---------------------------------------------------------------- blocks


CLOUDFLARE = b"<!DOCTYPE html><html><head><title>Just a moment...</title><body>cf</body></html>"


def test_block_page_raises(net):
    net.body = CLOUDFLARE
    with pytest.raises(sources.SourceError, match="not XML"):
        sources.fetch_feed(FEED)


def test_block_page_that_is_well_formed_xml_raises(net):
    net.body = b"<html><head><title>Just a moment</title></head><body>cf</body></html>"
    with pytest.raises(sources.SourceError, match="no usable items"):
        sources.fetch_feed(FEED)


def test_valid_feed_with_no_items_raises(net):
    net.body = rss()
    with pytest.raises(sources.SourceError, match="no usable items"):
        sources.fetch_feed(FEED)


def test_http_error_raises(monkeypatch):
    def refuse(request, timeout=None):
        raise HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(sources.urllib.request, "urlopen", refuse)
    with pytest.raises(sources.SourceError, match="403"):
        sources.fetch_feed(FEED)


def test_a_feed_answering_404_once_is_asked_again(monkeypatch):
    """YouTube's feed 404s on and off for a channel that exists."""
    answers = [HTTPError("u", 404, "Not Found", {}, None), FakeResponse(rss(rss_item()))]

    def flaky(request, timeout=None):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(sources.urllib.request, "urlopen", flaky)
    assert len(sources.fetch_feed(FEED)) == 1 and not answers


def test_a_feed_that_keeps_failing_still_raises_after_the_retries(monkeypatch):
    calls = []

    def refuse(request, timeout=None):
        calls.append(1)
        raise HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(sources.urllib.request, "urlopen", refuse)
    with pytest.raises(sources.SourceError, match="404"):
        sources.fetch_feed(FEED)
    assert len(calls) == sources._FEED_TRIES


def test_a_youtube_feed_is_asked_many_more_times_than_a_podcast(monkeypatch):
    """Measured: 4 good answers in 30, so four tries would lose the feed."""
    calls = []

    def refuse(request, timeout=None):
        calls.append(1)
        raise HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(sources.urllib.request, "urlopen", refuse)
    with pytest.raises(sources.SourceError, match="404"):
        sources.fetch_feed(YT_FEED)
    assert len(calls) == sources._YOUTUBE_FEED_TRIES > sources._FEED_TRIES


# ---------------------------------------------------------------- the age limit


def stamp(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%a, %d %b %Y %H:%M:%S +0000")


def test_only_the_last_seven_days_qualify(net):
    net.body = rss(
        rss_item(guid="inside", date=stamp(6.9)),
        rss_item(guid="outside", date=stamp(7.1)),
    )
    got = sources.fetch_feed(FEED)
    assert [ep.id for ep in got] == [f"show-{hashlib.sha1(b'inside').hexdigest()[:10]}"]
    assert got.skipped["too_old"] == 1


def test_older_episodes_are_counted_and_logged(net, caplog):
    net.body = rss(rss_item(guid="new", date=stamp(1)), *[rss_item(guid=f"old{i}", date=stamp(30 + i)) for i in range(5)])
    with caplog.at_level("INFO", logger="politics.sources"):
        got = sources.fetch_feed(FEED)
    assert len(got) == 1 and got.skipped["too_old"] == 5
    assert "skipped 5 older than 7 days" in caplog.text


def test_an_undated_episode_cannot_be_shown_to_be_recent(net):
    net.body = rss(rss_item(guid="new", date=stamp(1)), rss_item(guid="undated", date="not a date"))
    got = sources.fetch_feed(FEED)
    assert len(got) == 1 and got.skipped["undated"] == 1


def test_old_items_do_not_consume_the_limit(net):
    net.body = rss(*[rss_item(guid=f"old{i}", date=stamp(20 + i)) for i in range(3)], rss_item(guid="new", date=stamp(2)))
    assert len(sources.fetch_feed({**FEED, "limit": 1})) == 1


def test_an_old_episode_that_fails_a_filter_is_counted_under_that_filter(net):
    net.body = rss(rss_item(guid="off", title="Something else", date=stamp(30)))
    got = sources.fetch_feed({**FEED, "title_must_match": "Interview"})
    assert not got and got.skipped["title_must_match"] == 1 and not got.skipped["too_old"]


def test_a_feed_of_only_old_episodes_is_an_empty_list_not_an_error(net):
    net.body = rss(rss_item(guid="old", date=stamp(40)))
    got = sources.fetch_feed(FEED)
    assert got == [] and isinstance(got, list) and got.skipped["too_old"] == 1


def test_youtube_entries_are_age_limited_too(net):
    old = (NOW - timedelta(days=9)).isoformat()
    net.body = (YT_HEAD + yt_entry(video="newVideo123") + yt_entry(video="oldVideo123", published=old) + YT_TAIL).encode()
    got = sources.fetch_feed(YT_FEED)
    assert [ep.media_url[-11:] for ep in got] == ["newVideo123"] and got.skipped["too_old"] == 1


def test_real_config_limits_and_anchors():
    from politics.models import ANCHORS

    feeds = {f["id"]: f for f in sources.load_feeds()}
    assert {k: feeds[k]["limit"] for k in ("wh-gaggle", "call-me-back", "eventual")} == {
        "wh-gaggle": 8, "call-me-back": 3, "eventual": 3,
    }
    # George, 10 Nov 2026: French politics is not useful, so those feeds are off.
    assert "france-inter-8h20" not in feeds and "grand-jury" not in feeds
    for feed_id, principal in (("still-counting", "Nate Silver"), ("this-is-gavin-newsom", "Gavin Newsom")):
        assert (feeds[feed_id]["principal"], feeds[feed_id]["anchor"]) == (principal, "self_introduction")
        assert feeds[feed_id]["limit"] == 2 and feeds[feed_id]["lang"] == "en"
    assert all(feed["anchor"] in ANCHORS for feed in feeds.values())


def test_connection_dropped_mid_read_raises_source_error(monkeypatch, data_dir):
    class Dropped(FakeResponse):
        def read(self, *_):
            raise ConnectionResetError

    monkeypatch.setattr(sources.urllib.request, "urlopen", lambda r, timeout=None: Dropped())
    with pytest.raises(sources.SourceError, match="ConnectionResetError"):
        sources.fetch_feed(FEED)
    with pytest.raises(sources.SourceError, match="ConnectionResetError"):
        sources.fetch_audio(episode())


def test_leading_whitespace_is_not_mistaken_for_a_block(net):
    net.body = b"\n  " + rss(rss_item())
    assert len(sources.fetch_feed(FEED)) == 1


def test_browser_ua_only_when_the_feed_asks(net):
    def only_browsers(request):
        return rss(rss_item()) if "Mozilla" in request.get_header("User-agent") else CLOUDFLARE

    net.body = only_browsers
    assert len(sources.fetch_feed({**FEED, "browser_ua": True})) == 1
    with pytest.raises(sources.SourceError):
        sources.fetch_feed(FEED)


def test_plain_client_name_is_generic(net):
    net.body = rss(rss_item())
    sources.fetch_feed(FEED)
    agent = net.requests[0].get_header("User-agent")
    assert "Mozilla" not in agent and "@" not in agent


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://x/a.mp3", "-oProxy=x"])
def test_a_non_http_enclosure_is_unusable(net, url):
    net.body = rss(rss_item(guid="bad", url=url))
    with pytest.raises(sources.SourceError, match="no usable items"):
        sources.fetch_feed(FEED)


# ---------------------------------------------------------------- YouTube RSS


def test_youtube_fields(net):
    net.body = (YT_HEAD + yt_entry() + YT_TAIL).encode()
    ep = sources.fetch_feed(YT_FEED)[0]
    assert ep.id == "yt-" + hashlib.sha1(b"abcDEF12345").hexdigest()[:10]
    assert ep.media_url == ep.page_url == "https://www.youtube.com/watch?v=abcDEF12345"
    assert ep.published == "2026-11-09"
    assert ep.description == "The description"
    assert ep.principal == "Donald Trump"
    assert ep.seconds == 0


def test_youtube_shorts_are_skipped_even_with_a_matching_title(net):
    net.body = (YT_HEAD + yt_entry(video="shortshort1", kind="shorts/") + yt_entry() + YT_TAIL).encode()
    assert [ep.media_url[-11:] for ep in sources.fetch_feed(YT_FEED)] == ["abcDEF12345"]


def test_youtube_id_that_could_be_a_flag_is_unusable(net):
    net.body = (YT_HEAD + yt_entry(video="--exec=boom/x") + YT_TAIL).encode()
    with pytest.raises(sources.SourceError):
        sources.fetch_feed(YT_FEED)


# ---------------------------------------------------------------- audio


def episode(media="https://cdn.example/a.m4a", feed="show", id_="show-0123456789"):
    return Episode(id=id_, feed=feed, show="S", title="T", published="2026-11-09",
                   lang="en", page_url="https://show.example", media_url=media)


def test_rss_audio_is_transcoded_and_measured(net, data_dir, clip):
    net.body = clip.read_bytes()
    ep = episode()
    path = sources.fetch_audio(ep)
    assert path == data_dir / "audio" / "show-0123456789.mp3"
    assert ep.audio_path == str(path)
    assert ep.seconds == 4
    stream = stream_of(path)
    assert stream["codec_name"] == "mp3"
    assert stream["channels"] == 1
    assert stream["sample_rate"] == "16000"
    assert int(stream["bit_rate"]) == 32000
    assert sources.audio_parts(ep) == [sources.AudioPart(path, 0.0, 4.0)]


def test_audio_is_cached(net, data_dir, clip):
    net.body = clip.read_bytes()
    sources.fetch_audio(episode())
    sources.fetch_audio(episode())
    assert len(net.requests) == 1


def test_no_working_files_are_left_behind(net, data_dir, clip):
    net.body = clip.read_bytes()
    sources.fetch_audio(episode())
    assert sorted(p.name for p in (data_dir / "audio").iterdir()) == ["show-0123456789.mp3"]


def test_enclosure_uses_the_feeds_browser_ua(net, data_dir, clip, monkeypatch):
    monkeypatch.setattr(sources, "load_feeds", lambda: [{"id": "show", "browser_ua": True}])
    net.body = clip.read_bytes()
    sources.fetch_audio(episode())
    assert "Mozilla" in net.requests[0].get_header("User-agent")


def test_short_audio_is_refused_after_measuring(net, data_dir, clip, monkeypatch):
    monkeypatch.setattr(sources, "MIN_SECONDS", 180)
    net.body = clip.read_bytes()
    ep = episode()
    with pytest.raises(sources.EpisodeTooShort):
        sources.fetch_audio(ep)
    assert ep.seconds == 4


def test_html_in_place_of_audio_is_refused(net, data_dir):
    net.body = CLOUDFLARE
    net.headers = {"Content-Type": "text/html; charset=utf-8"}
    with pytest.raises(sources.SourceError, match="HTML"):
        sources.fetch_audio(episode())


def test_garbage_audio_is_refused_and_not_cached(net, data_dir):
    net.body = b"not audio at all"
    net.headers = {}
    with pytest.raises(sources.SourceError):
        sources.fetch_audio(episode())
    assert list((data_dir / "audio").iterdir()) == []


def test_truncated_download_is_refused(net, data_dir, clip):
    body = clip.read_bytes()
    net.body = body[:100]
    net.headers = {"Content-Length": str(len(body))}
    with pytest.raises(sources.SourceError, match="truncated"):
        sources.fetch_audio(episode())


def test_unsafe_episode_id_never_reaches_a_path(data_dir):
    with pytest.raises(sources.SourceError, match="unsafe"):
        sources.fetch_audio(episode(id_="../../etc/x"))


def test_oversized_audio_is_split_with_exact_offsets(net, data_dir, tmp_path, monkeypatch):
    long_clip = tmp_path / "long.m4a"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         "sine=frequency=330:duration=22", str(long_clip)],
        check=True,
    )
    # 22 s of 32 kbps is about 88 kB. Parts of 10 s are about 40 kB.
    monkeypatch.setattr(sources, "UPLOAD_LIMIT_BYTES", 60_000)
    monkeypatch.setattr(sources, "PART_SECONDS", 10.0)
    monkeypatch.setattr(sources, "PART_OVERLAP_SECONDS", 2.0)
    net.body = long_clip.read_bytes()
    ep = episode()

    whole = sources.fetch_audio(ep)
    parts = sources.audio_parts(ep)

    assert whole.stat().st_size > 60_000        # the whole file is kept for diarization
    assert [p.offset for p in parts] == [0.0, 8.0, 16.0]
    for part in parts[:-1]:
        assert part.seconds == pytest.approx(10.0, abs=0.15)
    assert parts[-1].seconds == pytest.approx(6.0, abs=0.15)
    for part in parts:
        assert part.path.exists() and part.path.stat().st_size <= 60_000
        assert stream_of(part.path)["sample_rate"] == "16000"
    # The last part reaches the end of the episode.
    assert parts[-1].offset + parts[-1].seconds == pytest.approx(ep.seconds, abs=0.2)
    assert len(net.requests) == 1
    sources.fetch_audio(episode())
    assert len(net.requests) == 1


def test_youtube_download_uses_the_required_argv(data_dir, clip, monkeypatch):
    real_run = subprocess.run
    seen = {}

    def run(argv, **kwargs):
        if argv[0] != "uvx":
            return real_run(argv, **kwargs)
        seen["argv"], seen["env"] = argv, kwargs["env"]
        template = argv[argv.index("-o") + 1]
        shutil.copy(clip, template.replace("%(ext)s", "m4a"))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(sources.subprocess, "run", run)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-reach-the-child")
    ep = episode(media="https://www.youtube.com/watch?v=abcDEF12345", feed="yt", id_="yt-0123456789")
    path = sources.fetch_audio(ep)

    argv = seen["argv"]
    assert argv[:9] == ["uvx", "--quiet", "--from", "yt-dlp[default]", "yt-dlp",
                        "--js-runtimes", "deno", "-f", "bestaudio/best"]
    assert argv[-2:] == ["--", ep.media_url]
    assert "OPENAI_API_KEY" not in seen["env"]
    assert ep.seconds == 4
    assert path.exists() and stream_of(path)["channels"] == 1


def test_youtube_with_no_output_file_raises(data_dir, monkeypatch):
    # yt-dlp exits 0 and writes nothing when --match-filters rejects a live stream.
    monkeypatch.setattr(
        sources.subprocess, "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""),
    )
    ep = episode(media="https://www.youtube.com/watch?v=abcDEF12345", feed="yt", id_="yt-0123456789")
    with pytest.raises(sources.SourceError, match="no file"):
        sources.fetch_audio(ep)


def test_non_youtube_non_http_media_is_refused(data_dir):
    with pytest.raises(sources.SourceError, match="not an http"):
        sources.fetch_audio(episode(media="file:///etc/passwd"))
