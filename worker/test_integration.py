"""Integration tests with every external service mocked.

These prove the properties that matter most:
  - The final timestamp comes from mock WORD data, never from candidate JSON.
  - The download subprocess is invoked as an argument array.
  - One failing VOD does not stop the rest of the batch.
  - Dashboard streamer changes are picked up by the next run.

Run: python -m pytest worker/test_integration.py -v
"""

from __future__ import annotations

import re

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audio  # noqa: E402
import nightly  # noqa: E402
import pipeline  # noqa: E402
from config import Config  # noqa: E402
from matching import Word  # noqa: E402
from quotes import EditorialStyle  # noqa: E402
from twitch import TwitchClient  # noqa: E402


@pytest.fixture
def cfg() -> Config:
    c = Config()
    c.twitch_client_id = "test-id"
    c.twitch_client_secret = "test-secret"
    c.openai_api_key = "test-key"
    c.ingest_secret = "test-ingest-secret-that-is-long-enough"
    c.dashboard_base_url = "http://dashboard.test"
    c.min_transcript_match = 0.86
    c.max_quotes_per_vod = 12
    return c


# ------------------------------------------------------------ twitch mocking


def _twitch_response(payload: dict, status: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = payload
    resp.headers = {}
    return resp


def test_twitch_oauth_and_discovery_filters_non_public_and_old_vods(cfg):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    recent = (now - timedelta(hours=3)).isoformat().replace("+00:00", "Z")
    stale = (now - timedelta(hours=100)).isoformat().replace("+00:00", "Z")

    with patch("twitch.requests.Session") as session_cls:
        session = session_cls.return_value
        session.post.return_value = _twitch_response(
            {"access_token": "app-token", "expires_in": 3600}
        )
        session.get.return_value = _twitch_response(
            {
                "data": [
                    {  # keep
                        "id": "111", "title": "VCT watch party", "duration": "3h20m10s",
                        "created_at": recent, "viewable": "public",
                        "url": "https://www.twitch.tv/videos/111",
                    },
                    {  # drop: subscriber-only, we never attempt a bypass
                        "id": "222", "title": "Subs only", "duration": "1h",
                        "created_at": recent, "viewable": "private",
                        "url": "https://www.twitch.tv/videos/222",
                    },
                    {  # drop: outside lookback
                        "id": "333", "title": "Old stream", "duration": "2h",
                        "created_at": stale, "viewable": "public",
                        "url": "https://www.twitch.tv/videos/333",
                    },
                    {  # drop: longer than the duration cap
                        "id": "444", "title": "Marathon", "duration": "20h",
                        "created_at": recent, "viewable": "public",
                        "url": "https://www.twitch.tv/videos/444",
                    },
                ]
            }
        )

        client = TwitchClient(cfg.twitch_client_id, cfg.twitch_client_secret)
        vods = client.recent_public_vods("u1", "tarik", lookback_hours=30, max_duration_hours=12)

    assert [v.id for v in vods] == ["111"]
    assert vods[0].title == "VCT watch party"  # real title, not a generic label
    assert vods[0].duration_seconds == 3 * 3600 + 20 * 60 + 10


def test_unresolved_logins_warn_but_do_not_fail_the_run(cfg):
    with patch("twitch.requests.Session") as session_cls:
        session = session_cls.return_value
        session.post.return_value = _twitch_response(
            {"access_token": "app-token", "expires_in": 3600}
        )
        session.get.return_value = _twitch_response(
            {"data": [{"login": "tarik", "id": "1"}]}
        )
        client = TwitchClient(cfg.twitch_client_id, cfg.twitch_client_secret)
        resolved, unknown = client.resolve_users(["tarik", "not_a_real_channel"])

    assert resolved == {"tarik": "1"}
    assert unknown == ["not_a_real_channel"]


def test_client_secret_is_never_placed_in_a_request_url(cfg):
    """Regression: query-string credentials leak into debug logs and proxies."""
    with patch("twitch.requests.Session") as session_cls:
        session = session_cls.return_value
        session.post.return_value = _twitch_response(
            {"access_token": "app-token", "expires_in": 3600}
        )
        client = TwitchClient("test-id", "super-secret-value")
        client._token_value()

    _, kwargs = session.post.call_args
    assert "params" not in kwargs, "credentials must not go in the query string"
    assert kwargs["data"]["client_secret"] == "super-secret-value"


def test_twitch_errors_never_echo_the_response_body(cfg):
    """A failed token call must not surface anything that could carry config."""
    from twitch import TwitchError

    with patch("twitch.requests.Session") as session_cls:
        session = session_cls.return_value
        session.post.return_value = _twitch_response(
            {"message": "invalid client secret super-secret-value"}, status=403
        )
        client = TwitchClient("test-id", "super-secret-value")
        with pytest.raises(TwitchError) as exc:
            client._token_value()

    assert "super-secret-value" not in str(exc.value)
    assert "403" in str(exc.value)


# ---------------------------------------------------------- download safety


def test_download_invokes_argument_array_never_a_shell_string(tmp_path, monkeypatch):
    (tmp_path / "source.mp3").write_bytes(b"fake audio")
    # Point the audio cache at the test's own directory. Without this the test
    # writes "fake audio" into the operator's real ~/.cache/vqd-audio.
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")

    # Popen, not run: the download is spawned in its own process group so a
    # timeout can kill the ffmpeg grandchild too.
    fake = MagicMock()
    fake.communicate.return_value = ("", "")
    fake.returncode = 0

    with patch("audio.subprocess.Popen", return_value=fake) as run_mock:
        audio.download_audio(
            "https://www.twitch.tv/videos/2607318820", tmp_path, timeout_seconds=60
        )

    args, kwargs = run_mock.call_args
    cmd = args[0]
    assert isinstance(cmd, list), "subprocess must receive an argument array"
    assert kwargs.get("shell") in (None, False), "shell=True is forbidden"
    assert cmd[0] == "yt-dlp"
    assert "https://www.twitch.tv/videos/2607318820" in cmd
    # Losing this silently restores the 41-minute hang.
    assert kwargs.get("start_new_session") is True


def test_youtube_download_enables_the_container_javascript_runtime(
        tmp_path, monkeypatch):
    (tmp_path / "source.webm").write_bytes(b"fake audio")
    monkeypatch.setattr(audio, "AUDIO_CACHE", tmp_path / "cache")
    fake = MagicMock()
    fake.communicate.return_value = ("", "")
    fake.returncode = 0

    with patch("audio.subprocess.Popen", return_value=fake) as run_mock:
        audio.download_audio(
            "https://www.youtube.com/watch?v=n1zEh4HBmkk",
            tmp_path,
            timeout_seconds=60,
        )

    cmd = run_mock.call_args.args[0]
    assert "--js-runtimes" in cmd
    assert cmd[cmd.index("--js-runtimes") + 1] == "node"


def test_download_refuses_non_twitch_urls_before_spawning_a_process(tmp_path):
    with patch("audio.subprocess.run") as run_mock:
        with pytest.raises(audio.AudioError):
            audio.download_audio("https://evil.example.com/videos/1", tmp_path)
    run_mock.assert_not_called()


# --------------------------------------------- the core verification property


def test_final_timestamp_comes_from_word_data_not_from_candidate_json(cfg):
    """The model lies about the timestamp; the matcher must overrule it."""
    # Long enough to be a real card: the substance filter rejects stubs, and
    # rightly so — a six-word fragment describes nothing. Three sentences,
    # because the deck will not ship a card that renders as one line.
    words = [
        Word("Sentinels", 8073.10, 8073.55),
        Word("are", 8073.60, 8073.80),
        Word("winning", 8073.85, 8074.40),
        Word("this", 8074.45, 8074.70),
        Word("entire", 8074.75, 8075.20),
        Word("tournament.", 8075.25, 8076.10),
        Word("Nobody", 8076.15, 8076.50),
        Word("else", 8076.55, 8076.90),
        Word("has", 8076.95, 8077.20),
        Word("been", 8077.25, 8077.45),
        Word("this", 8077.50, 8077.75),
        Word("consistent", 8077.80, 8078.40),
        Word("all", 8078.45, 8078.65),
        Word("year.", 8078.70, 8079.10),
        Word("The", 8079.15, 8079.35),
        Word("bracket", 8079.40, 8079.90),
        Word("is", 8079.95, 8080.10),
        Word("already", 8080.15, 8080.60),
        Word("decided", 8080.65, 8081.20),
    ]

    fake_proposal = [
        {
            "exact_quote": "Sentinels are winning this entire tournament. Nobody else has been this consistent all year. The bracket is already decided",
            "lead_in": "who wins the whole tournament",
            "context": "Discussing the bracket.",
            "reason": "falsifiable claim",
            "is_standalone_take": True,
            "market_title": None,
            "market_probability": None,
            "editorial_score": 0.9,
            # A deliberately wrong timestamp the model would love to supply:
            "start_seconds": 42.0,
        }
    ]

    with patch("pipeline.propose_candidates", return_value=fake_proposal):
        candidates, rejections = pipeline.extract_candidates(
            words=words * 12,  # long enough to form a window
            streamer="tarik",
            stream_title="VCT watch party",
            cfg=cfg,
            style=EditorialStyle(),
            market_json=[],
            market_as_of="2026-01-01T00:00:00Z",
        )

    assert candidates, f"expected a verified candidate, rejections={rejections}"
    top = candidates[0]
    assert top["startSeconds"] == 8073.10   # from the word tokens
    assert top["endSeconds"] == 8081.20
    assert top["startSeconds"] != 42.0      # the model's guess was discarded
    # Wording comes from the transcript; a verified team flag may be annotated
    # beside a team name, which is an addition to the card, not a rewording.
    assert re.sub(r"\s*[\U0001F1E6-\U0001F1FF]{2}\s*", " ", top["verbatimQuote"]).strip() == (
        "Sentinels are winning this entire tournament. Nobody else "
        "has been this consistent all year. The bracket is already decided"
    )
    assert top["transcriptConfidence"] >= 0.86
    assert top["timestampMatched"] is True


def test_ranked_lobby_reaction_is_rejected_by_production_pipeline(cfg):
    quote = "I think we lost them the minute we loaded into the game"
    words = [
        Word(token, i * 0.4, i * 0.4 + 0.3)
        for i, token in enumerate(quote.split())
    ]
    fake = [{
        "exact_quote": quote,
        "lead_in": "team's mindset from the start",
        "closer": "",
        "shelf_life": "hours",
        "context": "Playing a ranked lobby.",
        "reason": "vivid observation",
        "is_standalone_take": True,
        "market_title": None,
        "market_probability": None,
        "editorial_score": 0.9,
    }]

    with patch("pipeline.propose_candidates", return_value=fake):
        candidates, rejections = pipeline.extract_candidates(
            words=words * 12,
            streamer="tenz",
            stream_title="ranked",
            cfg=cfg,
            style=EditorialStyle(),
            market_json=[],
            market_as_of="2026-01-01T00:00:00Z",
        )

    assert candidates == []
    assert rejections.get("ranked_chatter:current lobby outcome", 0) >= 1


def test_hallucinated_candidate_is_dropped_entirely(cfg):
    words = [
        Word("we", 10.0, 10.2), Word("played", 10.3, 10.7), Word("well", 10.8, 11.0),
        Word("today", 11.1, 11.5), Word("against", 11.6, 12.0), Word("them", 12.1, 12.4),
    ]
    fake = [
        {
            "exact_quote": "I have inside information about the next roster move",
            "context": "Invented.",
            "tweet_draft": "A draft for a quote that was never spoken at all",
            "market_title": None, "market_probability": None, "editorial_score": 0.95,
        }
    ]
    with patch("pipeline.propose_candidates", return_value=fake):
        candidates, rejections = pipeline.extract_candidates(
            words=words * 15, streamer="tarik", stream_title="t", cfg=cfg,
            style=EditorialStyle(), market_json=[], market_as_of="2026-01-01T00:00:00Z",
        )
    assert candidates == []
    assert rejections.get("no_transcript_match", 0) >= 1


# ------------------------------------------------------- per-VOD isolation


class _UnlimitedLedger:
    """A ledger with no cap, for tests about something other than money."""

    def check(self, run_id: str = "") -> None:
        return None

    def summary(self) -> dict:
        return {
            "todayUsd": 0.0,
            "todayCalls": 0,
            "dailyCapUsd": 999.0,
            "allTimeUsd": 0.0,
            "allTimeCalls": 0,
        }


@pytest.mark.skip(reason="laptop batch runner copied from valorant-quote-desk; worker/nightly.py here is the Cloud Run entry point, tested in test_nightly_drain.py")
def test_one_failed_vod_does_not_stop_the_batch(cfg, monkeypatch):
    processed: list[str] = []

    class FakeDashboard:
        def __init__(self, *a, **k):
            self.updates = []

        def start_run(self, *a, **k):
            return "run-1"

        def fetch_worker_config(self):
            return {
                "streamers": [
                    {"twitchLogin": "tarik", "xHandle": "@tarik", "priority": "high"},
                    {"twitchLogin": "s0m", "xHandle": None, "priority": "medium"},
                ],
                "editorial": {"candidatesPerVod": 12, "maxDraftChars": 280},
                "schedule": {"destination": "dashboard"},
            }

        def completed_vod_ids(self):
            return set()

        def register_vods(self, vods):
            return [v["id"] for v in vods]

        def claim_vod(self, vod_id, owner, lease_seconds):
            return True

        def update_vod(self, vod_id, status, **kw):
            self.updates.append((vod_id, status))

        def save_transcript(self, *a, **k):
            return 0

        def ingest(self, payload):
            return len(payload["quotes"])

        def finish_run(self, run_id, **stats):
            self.final = stats

    fake_dash = FakeDashboard()
    monkeypatch.setattr(nightly, "DashboardClient", lambda *a, **k: fake_dash)

    class FakeTwitch:
        def __init__(self, *a, **k):
            pass

    monkeypatch.setattr(nightly, "TwitchClient", lambda *a, **k: FakeTwitch())
    monkeypatch.setattr(
        nightly,
        "discover_vods",
        lambda cfg_, client, twitch: (
            [
                {"id": "111", "streamer": "tarik", "url": "https://www.twitch.tv/videos/111",
                 "title": "Broken stream", "createdAt": "2026-01-01T00:00:00Z",
                 "durationSeconds": 3600.0, "priority": "high", "xHandle": "@tarik"},
                {"id": "222", "streamer": "s0m", "url": "https://www.twitch.tv/videos/222",
                 "title": "Good stream", "createdAt": "2026-01-01T00:00:00Z",
                 "durationSeconds": 3600.0, "priority": "medium", "xHandle": None},
            ],
            [],
        ),
    )

    def fake_process(vod_url, streamer, cfg_, **kwargs):
        if "111" in vod_url:
            raise audio.AudioError("yt-dlp exploded")
        processed.append(streamer)
        return pipeline.PipelineResult(
            vod_id="222", streamer=streamer, stream_title="Good stream",
            vod_url=vod_url, processed_hours=1.0,
            quotes=[{"vodUrl": vod_url, "streamTitle": "Good stream"}],
        )

    monkeypatch.setattr(nightly, "process_vod", fake_process)
    # The real ledger would refuse to start a run once the day's cap is spent,
    # which is correct behaviour but has nothing to do with per-VOD isolation.
    monkeypatch.setattr(nightly, "default_ledger", lambda: _UnlimitedLedger())

    summary = nightly.run_batch(cfg, trigger="manual")

    assert processed == ["s0m"], "the healthy VOD must still be processed"
    assert summary["failed"] == 1
    assert summary["processed"] == 1
    assert summary["status"] == "partial"
    assert ("111", "failed") in fake_dash.updates


@pytest.mark.skip(reason="laptop batch runner copied from valorant-quote-desk; worker/nightly.py here is the Cloud Run entry point, tested in test_nightly_drain.py")
def test_dashboard_streamer_changes_reach_the_next_run(cfg, monkeypatch):
    """A streamer added in the dashboard appears in the worker's next discovery."""
    calls = {"n": 0}

    class FakeDashboard:
        def fetch_worker_config(self):
            calls["n"] += 1
            # Second call reflects a streamer added via the dashboard UI.
            streamers = [{"twitchLogin": "tarik", "xHandle": "@tarik", "priority": "high"}]
            if calls["n"] > 1:
                streamers.append(
                    {"twitchLogin": "tenz", "xHandle": "@TenZ", "priority": "medium"}
                )
            return {"streamers": streamers, "editorial": {}, "schedule": {}}

        def completed_vod_ids(self):
            return set()

    class FakeTwitch:
        def resolve_users(self, logins):
            return ({l: f"id-{l}" for l in logins}, [])

        def recent_public_vods(self, user_id, login, **kwargs):
            return []

    dash = FakeDashboard()
    twitch = FakeTwitch()

    _, warn1 = nightly.discover_vods(cfg, dash, twitch)
    _, warn2 = nightly.discover_vods(cfg, dash, twitch)

    assert calls["n"] == 2
    assert warn1 == [] and warn2 == []


# ----------------------------------------------------------------- scheduling


@pytest.mark.skip(reason="laptop batch runner copied from valorant-quote-desk; worker/nightly.py here is the Cloud Run entry point, tested in test_nightly_drain.py")
def test_next_run_time_is_timezone_aware_across_dst():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    london = ZoneInfo("Europe/London")

    # British Summer Time (UTC+1)
    summer = datetime(2026, 7, 1, 12, 0, tzinfo=london)
    target = nightly.next_run_time(summer, "23:00", "Europe/London")
    assert target.hour == 23
    assert target.utcoffset().total_seconds() == 3600

    # Greenwich Mean Time (UTC+0)
    winter = datetime(2026, 1, 15, 12, 0, tzinfo=london)
    target = nightly.next_run_time(winter, "23:00", "Europe/London")
    assert target.hour == 23
    assert target.utcoffset().total_seconds() == 0


@pytest.mark.skip(reason="laptop batch runner copied from valorant-quote-desk; worker/nightly.py here is the Cloud Run entry point, tested in test_nightly_drain.py")
def test_next_run_rolls_to_tomorrow_when_time_has_passed():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    london = ZoneInfo("Europe/London")
    late = datetime(2026, 7, 1, 23, 30, tzinfo=london)
    target = nightly.next_run_time(late, "23:00", "Europe/London")
    assert target.day == 2
    assert target.hour == 23


# ------------------------------------------- the transcriber's fault, not his

# The real FNS transcript of 30 September 2026, as whisper-1 returned it:
# lowercase, no commas, no full stops anywhere in 298 words.
FNS_UNPUNCTUATED = (
    "they're a dead team i expected this i expect their players to play way "
    "more free and they are and they're winning every single clutch like these "
    "players are g on g2 have always been talented but through constantly "
    "wanting this perfection that they strive for as a team individually they "
    "dip in form this is the first time their team is dead so they're not "
    "dipping in form anymore they're not looking for perfection they're "
    "trialing for other teams and therefore all their individual capabilities "
    "are going to be at their best i can't blame g2 here it's only map one"
)

# One of the five quotes a single pass threw away. Five complete statements.
FNS_QUOTE = (
    "this is the first time their team is dead so they're not dipping in form "
    "anymore they're not looking for perfection they're trialing for other "
    "teams and therefore all their individual capabilities are going to be at "
    "their best"
)


def _flat_words(text: str) -> list[Word]:
    """Word tokens with no silence between them, as that clip's really were.

    Every one of the clip's 297 word gaps was 0.0s except a single 0.1s: the
    audio that cost the punctuation flattened the alignment too, so there are
    no pauses to segment on either.
    """
    return [
        Word(token, i * 0.22, (i + 1) * 0.22)
        for i, token in enumerate(text.split())
    ]


def _fns_proposal(quote: str) -> list[dict]:
    return [{
        "exact_quote": quote,
        "lead_in": "why G2's players look freer now",
        "closer": "",
        "shelf_life": "days",
        "context": "Reacting to G2 being eliminated.",
        "reason": "explains a result with a mechanism",
        "is_standalone_take": True,
        "market_title": None,
        "market_probability": None,
        "editorial_score": 0.9,
    }]


def test_a_flat_unpunctuated_quote_is_dropped_for_length_not_for_run_on(cfg):
    """The FNS clip end to end, under the three-line floor.

    This clip is the worst case the transcriber produces: no punctuation to
    break on, and a flat alignment with no pauses either. The run-on rail
    stands down, correctly — a quote must not be charged for punctuation the
    document never had. But with no terminators, no capitals and no pauses,
    there is nothing for `split_into_beats` to cut at, so the card can only
    render as a single line, and the editor does not want single-line cards:
    "i want my quote deck to provide quotes that are multiple lines".

    So it is dropped — and the assertion that matters is WHY. The run-on rail
    must still be the thing that stays silent here; the drop is a length call.
    """
    with patch("pipeline.propose_candidates",
               return_value=_fns_proposal(FNS_QUOTE)):
        candidates, rejections = pipeline.extract_candidates(
            words=_flat_words(FNS_UNPUNCTUATED),
            streamer="fns",
            stream_title="FNS Talks About G2 & Teams Making Changes For VCT 2027",
            cfg=cfg,
            style=EditorialStyle(),
            market_json=[],
            market_as_of="2026-09-30T00:00:00Z",
        )

    assert candidates == []
    # The run-on rail is still stood down: it is not what dropped this.
    assert not any(reason.startswith("run_on") for reason in rejections)
    assert any(reason.startswith("one_liner") for reason in rejections), rejections


def test_a_genuine_run_on_is_still_rejected_by_the_production_pipeline(cfg):
    """Standing the rail down is about evidence, not about giving up.

    Same unpunctuated transcript shape, but the alignment kept its pauses — so
    a span containing none of them really is one unbroken breath.
    """
    breath = (
        "kicks has gone from been someone who i think was almost purely in "
        "that supportive element like i'm the smokes guy i'm the throwing the "
        "paranoia guy to actually putting up positive stat lines"
    )
    transcript = f"anyway {breath} and that is the whole change for him this year"

    # One real pause, right at the end, well away from the quoted span.
    words: list[Word] = []
    clock = 0.0
    tokens = transcript.split()
    for index, token in enumerate(tokens):
        words.append(Word(token, clock, clock + 0.22))
        clock += 0.22 + (0.6 if index == len(tokens) - 8 else 0.0)

    with patch("pipeline.propose_candidates",
               return_value=_fns_proposal(breath)):
        candidates, rejections = pipeline.extract_candidates(
            words=words * 2,
            streamer="sliggytv",
            stream_title="VCT review",
            cfg=cfg,
            style=EditorialStyle(),
            market_json=[],
            market_as_of="2026-09-30T00:00:00Z",
        )

    assert candidates == []
    assert any(
        reason.startswith("run_on") and "no pause" in reason
        for reason in rejections
    ), rejections

