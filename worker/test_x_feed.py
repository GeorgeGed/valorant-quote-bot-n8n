"""X video posts from the VAL Board (George, 21 Dec 2026: yes to X videos, no X spend).

worker/x_inbox.py copies the board's waiting video posts into the clip inbox, and the clip pass reads
them like a YouTube channel. These hold the parts that must never move:

- the poller only ever READS the board (one Firestore request, runQuery) and fetches only
  video.twimg.com files; nothing here calls X, and nothing writes to val-desk;
- in a post only speech names a speaker. Read with the YouTube title rules, 18 of the 23 video
  posts 16-20 Dec that named anybody were wrong: plays ("NIZ gets the 1V4 clutch"), quote-posts,
  and @nAts__ss taken for nAts's YouTube channel;
- an X post's audio is read only from its inbox copy, never downloaded again, and its date comes
  off its own id.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import audio  # noqa: E402
import clip_channels as cc  # noqa: E402
import clip_subject  # noqa: E402
import source_credit  # noqa: E402
import video_sources  # noqa: E402
import x_inbox  # noqa: E402

VIDEO = "https://video.twimg.com/amplify_video/2133642630915334144/vid/avc1/1280x720/KrVbB_SXMtv2RSG8.mp4?tag=29"


def cand(tid="2133696984221643218", author="Sentinels", text="@valynfps finally said the thing",
         lang="en", ms=41_082, posted="2026-12-17T22:52:57.000Z", media="2133696900000000000", variants=None):
    return {"tweetId": tid, "author": author, "authorName": author, "text": text, "lang": lang,
            "durationMs": ms, "postedAt": posted, "mediaId": media, "views": 3490, "group": "team",
            "variants": variants if variants is not None else [
                {"url": VIDEO.replace("1280x720", "480x270"), "bitrate": 256_000, "w": 480, "h": 270},
                {"url": VIDEO, "bitrate": 2_176_000, "w": 1280, "h": 720},
                {"url": VIDEO.replace("1280x720", "1920x1080"), "bitrate": 10_368_000, "w": 1920, "h": 1080}]}


# ------------------------------------------------------------- the board, read only

class FakeSession:
    def __init__(self, answer=None):
        self.calls, self.answer = [], answer or []

    def post(self, url, json=None, timeout=None, headers=None):
        self.calls.append((url, json))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: self.answer)


@pytest.mark.parametrize("method,url,body", [
    ("PATCH", x_inbox.QUERY_URL, {"structuredQuery": {}}),
    ("DELETE", x_inbox.QUERY_URL, {"structuredQuery": {}}),
    ("POST", x_inbox.QUERY_URL.replace(":runQuery", ":commit"), {"structuredQuery": {}}),
    ("POST", x_inbox.QUERY_URL.replace(":runQuery", ":batchWrite"), {"writes": []}),
    ("POST", x_inbox.QUERY_URL, {"structuredQuery": {}, "newTransaction": {}}),
    ("POST", x_inbox.QUERY_URL, {"writes": [{"update": {}}]}),
])
def test_the_reader_sends_nothing_but_a_query(method, url, body):
    session = FakeSession()
    with pytest.raises(PermissionError):
        x_inbox.BoardReader("token", session).send(method, url, body)
    assert session.calls == []


def test_the_waiting_query_reads_clipseen_waiting_rows_as_plain_values():
    doc = {"name": "projects/valbot-desk/databases/(default)/documents/clipseen/t1", "fields": {
        "status": {"stringValue": "waiting"},
        "cand": {"mapValue": {"fields": {
            "tweetId": {"stringValue": "1"}, "durationMs": {"integerValue": "41082"},
            "views": {"doubleValue": 3.5}, "sensitive": {"booleanValue": False},
            "variants": {"arrayValue": {"values": [{"mapValue": {"fields": {"w": {"integerValue": "720"}}}}]}},
            "poster": {"nullValue": None}}}}}}
    session = FakeSession([{"document": doc}, {"readTime": "2026-12-21T00:00:00Z"}])
    rows = x_inbox.BoardReader("token", session).waiting()
    assert rows == {"t1": {"status": "waiting", "cand": {
        "tweetId": "1", "durationMs": 41082, "views": 3.5, "sensitive": False,
        "variants": [{"w": 720}], "poster": None}}}
    (url, body), = session.calls
    assert url.endswith("/documents:runQuery")
    query = body["structuredQuery"]
    assert query["from"] == [{"collectionId": "clipseen"}]
    assert query["where"]["fieldFilter"]["value"] == {"stringValue": "waiting"}


def test_only_video_twimg_mp4s_are_fetched():
    for url in ("https://x.com/Sentinels/status/1", "https://pbs.twimg.com/media/a.jpg",
                "http://video.twimg.com/a.mp4", "https://video.twimg.com.evil.example/a.mp4",
                "https://video.twimg.com/a.m3u8"):
        with pytest.raises(ValueError):
            x_inbox.download(url, Path("/nonexistent/never-written.mp4"), session=object())


def test_a_post_needs_an_id_an_account_and_a_twimg_video():
    assert x_inbox.post_of({"cand": cand()})["tweetId"] == "2133696984221643218"
    assert x_inbox.post_of({"cand": cand(tid="abc")}) is None
    assert x_inbox.post_of({"cand": cand(author="not a handle")}) is None
    assert x_inbox.post_of({"cand": cand(variants=[{"url": "https://example.com/a.mp4", "bitrate": 1}])}) is None
    assert x_inbox.post_of({"status": "rejected"}) is None


def test_the_copy_is_720p_when_it_fits_and_smaller_when_it_does_not():
    variants = cand()["variants"]
    assert x_inbox.best_variant(variants, 41_082)["w"] == 1280       # 128 kb/s sound, not 32
    long = [v for v in variants if v["w"] != 1280] + [
        {"url": VIDEO.replace("1280x720", "640x360"), "bitrate": 832_000, "w": 640, "h": 360},
        {"url": VIDEO, "bitrate": 2_176_000, "w": 1280, "h": 720}]
    assert x_inbox.best_variant(long, 120_000)["w"] == 640           # 720p is 34 MB at 2 minutes
    assert x_inbox.best_variant(variants[2:], 120_000)["w"] == 1920  # nothing fits: the smallest there is


def test_the_plan_copies_each_readable_post_once():
    rows = {
        "t1": {"cand": cand(tid="111111", posted="2026-12-20T10:00:00Z", media="m1")},
        "t2": {"cand": cand(tid="222222", posted="2026-12-20T09:00:00Z", media="m2")},
        "t3": {"cand": cand(tid="333333", posted="2026-12-20T11:00:00Z", media="m1")},  # m1 again: a repost
        "t4": {"cand": cand(tid="444444", media="m4")},                      # copied before
        "t5": {"cand": cand(tid="555555", media="m5", ms=9_000)},            # under 20 s
        "t6": {"cand": cand(tid="666666", media="m6", lang="pt")},
        "t7": {"cand": cand(tid="777777", media="m7", ms=130_000)},
        "t8": {"cand": cand(tid="888888", posted="2026-12-20T12:00:00Z", media="m8", lang="qme")},  # emoji only
        "t9": {"status": "waiting"},
    }
    todo, why = x_inbox.plan(rows, {"444444"}, set())
    assert [p["tweetId"] for p in todo] == ["222222", "111111", "888888"]
    assert why == {"same video as a post copied before": 1, "copied before": 1,
                   "shorter than the clip pass reads": 1, "not English by X's tag": 1,
                   "longer than the board keeps": 1, "no readable post": 1}


def test_the_inbox_record_is_what_the_clip_pass_reads():
    now = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
    meta = x_inbox.meta_for(x_inbox.post_of({"cand": cand(text="@valynfps finally\nsaid it https://t.co/x")}), now)
    assert meta["id"] == "x-2133696984221643218" and meta["audio"] == "x-2133696984221643218.mp4"
    assert meta["channel"] == "x-sentinels" and meta["account"] == "Sentinels" and meta["platform"] == "x"
    assert meta["url"] == "https://x.com/Sentinels/status/2133696984221643218"
    assert meta["uploadDate"] == "20261217" and meta["seconds"] == 41
    assert meta["title"] == "@valynfps finally said it"            # one line, links out
    assert meta["text"] == "@valynfps finally\nsaid it https://t.co/x"   # the post as written


def test_a_dry_run_from_a_saved_dump_copies_into_a_folder(tmp_path, monkeypatch, capsys):
    dump = tmp_path / "dump.json"
    dump.write_text(json.dumps({"t2133696984221643218": {"status": "waiting", "cand": cand()},
                                "t9": {"status": "rejected"}}))
    fetched = []

    def fake_download(url, dest, session=None):
        fetched.append(url)
        dest.write_bytes(b"\0" * 20_000)
        return 20_000

    monkeypatch.setattr(x_inbox, "download", fake_download)
    out = tmp_path / "inbox"
    assert x_inbox.main(["--rows-file", str(dump), "--out", str(out)]) == 0
    summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert summary["waiting"] == 1 and summary["copied"] == 1 and summary["failed"] == 0
    assert fetched == [VIDEO]
    folder = out / "x-sentinels"
    assert (folder / "x-2133696984221643218.mp4").stat().st_size == 20_000
    assert json.loads((folder / "x-2133696984221643218.json").read_text())["tweetId"] == "2133696984221643218"
    # A second run finds it there and copies nothing.
    assert x_inbox.main(["--rows-file", str(dump), "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["skipped"] == {"copied before": 1}


class FakeBlob:
    def __init__(self, name, days_old, metadata=None):
        self.name, self.metadata, self.deleted = name, metadata or {}, False
        self.time_created = datetime.now(timezone.utc) - timedelta(days=days_old)

    def delete(self):
        self.deleted = True


def test_the_prune_deletes_only_its_own_old_copies():
    inbox = object.__new__(x_inbox.BucketInbox)
    blobs = [FakeBlob("youtube/x-sentinels/x-2133696984221643218.mp4", 30),
             FakeBlob("youtube/x-sentinels/x-2133696984221643218.json", 30),
             FakeBlob("youtube/x-sentinels/x-2134000000000000000.mp4", 1),
             FakeBlob("youtube/x-sentinels/notes.txt", 30),
             FakeBlob("youtube/x-sentinels/_sources.json", 30),
             FakeBlob("youtube/x-old/sub/x-1.mp4", 30)]
    inbox._listed = blobs
    assert inbox.prune(datetime.now(timezone.utc)) == 2
    assert [b.deleted for b in blobs] == [True, True, False, False, False, False]


def test_the_bucket_listing_knows_posts_and_videos_already_copied():
    inbox = object.__new__(x_inbox.BucketInbox)
    inbox._listed = [FakeBlob("youtube/x-a/x-111111.json", 1, {"tweetId": "111111", "mediaId": "m1"}),
                     FakeBlob("youtube/x-a/x-222222.json", 1),
                     FakeBlob("youtube/x-a/x-333333.mp4", 1)]
    assert inbox.existing() == ({"111111", "222222"}, {"m1"})


# ------------------------------------------------------------- who is talking

@pytest.mark.parametrize("account,text,speaker", [
    ("teamrrqofficial", "Get to know the man calling the shots for RRQ VALORANT. \U0001F451\n\n"
                        "A quick chat with our new IGL, @xavi8k_ ! \U0001F1F5\U0001F1ED", "xavi8k"),
    ("valesportsna", "\U0001F5E3\uFE0F\U0001F5E3\uFE0F @ToozyVAL \U0001F5E3\uFE0F\U0001F5E3\uFE0F\n\n#VCTAmericas Kickoff",
     "Toozy"),
    ("Sentinels", "never thought this day would come\n\n@valynfps finally said the thing https://t.co/f7nztQRIo3",
     "valyn"),
    ("RocketBullets", 'S1Mon \U0001F1F9\U0001F1FC: "VCT CN, I\'m coming!"\n\nAQ are one win from China Kickoff.', "S1Mon"),
    ("erafps", 'Lukxos \U0001F1E7\U0001F1F7 opinion on Canezerra \U0001F1FA\U0001F1F8\n\n"Dude, I hate this guy."', "lukxo"),
    ("vct_emea", "\U0001F399\uFE0F @valynfps on the new map pool", "valyn"),
    ("vct_emea", "Hear from @valynfps after the win", "valyn"),
    ("vct_emea", '"We just have to keep going" - @valynfps', "valyn"),
])
def test_a_post_that_says_who_is_talking_names_him(account, text, speaker):
    subject = clip_subject.resolve_x(account, text)
    assert subject.handle.lower() == speaker.lower(), subject


@pytest.mark.parametrize("account,text", [
    ("vctpacific", "NIZ gets the 1V4 clutch to close out the half"),            # a play, whatever the verb
    ("vctpacific", "JUST IN TIME \U0001F633 Laz gets the kill onto Swifty to tie the score"),
    ("vct_emea", "An ACE for bipo to close it out \U0001F44C"),
    ("vct_emea", "kozzy you can't make it look this easy..."),
    ("fifipopbase", "FIFTY FIFTY\u2019s Athena talks about her most played VALORANT agents"),  # a singer
    ("THESPIKEGG", "We asked the VALORANT community the most important question. Who\u2019s shorter, Sato or OXY?"),
    ("HereticsVal", "We sat down with our new roster for a full 1 hour podcast."),
    ("nAts__ss", "It's time to run it back"),                    # never his YouTube channel's owner
    ("OfficialBoaster", "I will call this one the boaster special"),
    ("alexRr", "Its ragebait but here my thoughts about not smoking the bomb"),  # his text, the round's audio
    ("TrickVAL", "this is crazy\n\nQuoting @valynfps on 2026-12-17 (https://x.com/valynfps/status/1): "
                 "valyn says he is staying"),                     # the quoted post is not this one
    ("RocketBullets", 'lukxo on SEN canezerra :\n\n"Makes sense. I\'m a Canezerra hater."\n\n'
                      'shaW: "Has he annoyed you a lot in ranked?"\n\n"A lot."'),  # two voices written out
    ("vct_emea", "A quick chat with @valynfps and @ToozyVAL"),
    ("vct_emea", "Sentinels comms from the final round \U0001F3A4"),
])
def test_a_post_that_does_not_say_who_is_talking_names_nobody(account, text):
    subject = clip_subject.resolve_x(account, text)
    assert not subject.handle and subject.refusal, subject


def test_an_account_the_board_lists_is_kept_with_the_roster_note(monkeypatch):
    monkeypatch.setattr(clip_subject, "x_accounts", lambda: {"zz_rookie_fps": "ZzRookie"})
    subject = clip_subject.resolve_x("teamrrqofficial", "A quick chat with our new IGL, @zz_rookie_fps!")
    assert subject.handle == "ZzRookie" and not subject.verified
    assert any("does not resolve to anyone on the roster" in n for n in subject.notes)
    # An unknown @handle the board does not list is nobody.
    assert not clip_subject.resolve_x("teamrrqofficial", "A quick chat with our new IGL, @zz_other_fps!").handle


def test_a_players_own_account_speaks_only_when_the_post_says_he_is_talking(monkeypatch):
    monkeypatch.setattr(clip_subject, "x_accounts", lambda: {"valynfps": "valyn"})
    assert clip_subject.resolve_x("valynfps", "Q&A time, ask me anything").handle == "valyn"
    assert clip_subject.resolve_x("valynfps", "\U0001F399\uFE0F").handle == "valyn"
    assert not clip_subject.resolve_x("valynfps", "4k on Ascent").handle


# ------------------------------------------------------------- the clip pass

def write_post(folder: Path, **kw) -> dict:
    post = x_inbox.post_of({"cand": cand(**kw)})
    meta = x_inbox.meta_for(post, datetime.now(timezone.utc))
    meta["uploadDate"] = datetime.now(timezone.utc).strftime("%Y%m%d")
    (folder / meta["channel"]).mkdir(parents=True, exist_ok=True)
    (folder / meta["channel"] / meta["audio"]).write_bytes(b"\0" * 200_000)
    (folder / meta["channel"] / f"{meta['id']}.json").write_text(json.dumps(meta))
    return meta


def test_x_folders_are_the_feeds_own_and_can_be_turned_off(tmp_path, monkeypatch):
    for name in ("x-sentinels", "x-vct_emea", "Sentinels", "x-Bad.Name"):
        (tmp_path / name).mkdir()
    (tmp_path / "x-file.json").write_text("{}")
    assert video_sources.x_folders(tmp_path) == ["x-sentinels", "x-vct_emea"]
    monkeypatch.setenv("VQD_X_FEED", "0")
    assert video_sources.x_folders(tmp_path) == []
    monkeypatch.delenv("VQD_X_FEED")
    monkeypatch.delenv("VQD_YOUTUBE_INBOX", raising=False)
    assert video_sources.x_folders() == []                       # no inbox (the Mac): no X folders
    assert "x" not in video_sources.PLATFORMS                       # the Mac never fetches X itself


def test_an_inbox_post_reaches_the_survey_with_its_words(tmp_path, monkeypatch):
    meta = write_post(tmp_path)
    monkeypatch.setattr(cc, "INBOX", tmp_path)
    clip, = cc.recent_clips("x-sentinels")
    assert clip["platform"] == "x" and clip["account"] == "Sentinels" and clip["lang"] == "en"
    assert clip["text"] == meta["text"] and clip["url"] == meta["url"]
    assert cc.min_seconds(clip) == 20


def survey(tmp_path, monkeypatch, clips, seen=None):
    processed = []

    def fake_process(clip, login, deadline, host="", source_host_unverified=False, notes=None):
        processed.append((clip["id"], login, notes))
        return True, 1

    (tmp_path / "seen.json").write_text(json.dumps(seen or {}))
    monkeypatch.setattr(cc, "SEEN_PATH", tmp_path / "seen.json")
    monkeypatch.setattr(cc, "recent_clips", lambda channel, limit=15: [c for c in clips if c["channel"] == channel])
    monkeypatch.setattr(cc, "process_clip", fake_process)
    monkeypatch.setattr(sys, "argv", ["clip_channels.py", "--channels", *sorted({c["channel"] for c in clips})])
    cc.main()
    return processed, json.loads((tmp_path / "seen.json").read_text())


def x_clip(tid, text, lang="en", seconds=41, account="Sentinels"):
    return {"id": f"x-{tid}", "seconds": seconds, "title": " ".join(text.split()), "text": text,
            "channel": f"x-{account.lower()}", "account": account, "platform": "x", "lang": lang,
            "position": 0, "uploadDate": "20261217", "url": f"https://x.com/{account}/status/{tid}"}


def test_the_survey_transcribes_only_a_post_that_names_its_speaker(tmp_path, monkeypatch):
    clips = [x_clip("111111", "never thought this day would come\n\n@valynfps finally said the thing"),
             x_clip("222222", "NIZ gets the 1V4 clutch to close out the half", account="vctpacific"),
             x_clip("333333", "@valynfps fala sobre a FNATIC", lang="pt")]
    processed, seen = survey(tmp_path, monkeypatch, clips)
    (cid, login, notes), = processed
    assert cid == "x-111111" and login.lower() == "valyn"
    assert any("X post by @Sentinels names" in n and "listen before posting" in n for n in notes)
    assert seen["x-111111"]["platform"] == "x" and seen["x-111111"]["cards"] == 1
    assert seen["x-222222"]["skipped"] == "the post does not say who is talking"
    assert "not English" in seen["x-333333"]["skipped"]


def test_the_survey_stops_at_the_days_x_cap(tmp_path, monkeypatch):
    today = datetime.now(timezone.utc).isoformat()
    seen = {f"x-{i}": {"login": "valyn", "cards": 1, "at": today, "platform": "x"} for i in range(cc.X_PER_DAY)}
    processed, after = survey(tmp_path, monkeypatch, [x_clip("999999", "@valynfps finally said the thing")], seen)
    assert processed == [] and "x-999999" not in after          # waits for tomorrow, not refused


def test_an_x_card_names_the_account_and_the_post(tmp_path, monkeypatch):
    class Result:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(cmd, **kwargs):
        assert "yt-dlp" not in " ".join(map(str, cmd))
        if "--output" in cmd:
            Path(cmd[cmd.index("--output") + 1]).write_text(json.dumps(
                {"quotes": [{"verbatimQuote": "I would rather that have happened than been told late"}]}))
        return Result()

    monkeypatch.setattr(cc, "WORK_DIR", tmp_path)
    monkeypatch.setattr(cc.subprocess, "run", fake_run)
    clip = x_clip("2133696984221643218", "@valynfps finally said the thing")
    clip["postedAt"] = "2026-12-17T22:52:57.000Z"
    ok, _ = cc.process_clip(clip, "valyn", time.monotonic() + 300, notes=["X post by @Sentinels names valyn"])
    assert ok
    quote = json.loads((tmp_path / f"c-clip-{clip['id']}.json").read_text())["quotes"][0]
    assert quote["clipChannel"] == "@Sentinels" and quote["clipPlatform"] == "x"
    assert quote["clipUrl"] == "https://x.com/Sentinels/status/2133696984221643218"
    assert quote["clipUploaded"] == "2026-12-17"
    assert "X post by @Sentinels names valyn" in quote["_warnings"]
    assert any("from a Sentinels clip" in w for w in quote["_warnings"])


# ------------------------------------------------------------- audio and the credit line

def test_an_x_post_url_is_a_source_but_x_itself_is_not():
    url = "https://x.com/Sentinels/status/2133696984221643218"
    assert audio.validate_vod_url(url) == url
    for bad in ("https://x.com/home", "https://x.com/Sentinels", "https://twitter.com/Sentinels/status/1",
                "https://x.com/Sentinels/status/2133696984221643218?s=20", "https://x.com/a/status/1; rm -rf /"):
        with pytest.raises(audio.AudioError):
            audio.validate_vod_url(bad)


def test_an_x_posts_audio_comes_only_from_its_inbox_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    monkeypatch.setattr(audio, "_spawn_owned_download_process",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("yt-dlp must not run for X")))
    url = "https://x.com/Sentinels/status/2133696984221643218"
    with pytest.raises(audio.AudioError, match="inbox copy"):
        audio.download_audio(url, tmp_path / "work")
    (tmp_path / "cache").mkdir(exist_ok=True)
    (tmp_path / "cache" / f"{audio._cache_key(url, None, None)}.mp4").write_bytes(b"\0" * 200_000)
    got = audio.download_audio(url, tmp_path / "work")
    assert got.name == "source.mp4" and got.stat().st_size == 200_000


def test_an_x_post_is_dated_by_its_id_and_credited_to_its_account(monkeypatch):
    monkeypatch.setattr(source_credit.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no yt-dlp for X")))
    url = "https://x.com/Sentinels/status/2133696984221643218"
    assert datetime.fromtimestamp(source_credit.x_post_timestamp(url), timezone.utc) == \
        datetime(2026, 12, 17, 22, 52, 57, tzinfo=timezone.utc)
    assert source_credit.credit_line("valyn", url, "@Sentinels") == "[@Sentinels on X, Dec 17]"
    assert source_credit.x_post_timestamp("https://www.twitch.tv/videos/1") is None
