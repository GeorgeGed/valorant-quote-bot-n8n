"""The nightly chain, assembled once instead of by hand each night.

Every step in nightly_run.py encodes a bug that cost a rebuild during the day
it was written:

  * clips pulled without checking dates -> a run on three-week-old material
  * clips run as --streamer youtube -> cards bylined "🎙️ youtube on ..."
  * --save-json instead of --output -> ten videos failed identically
  * artifacts in /tmp -> wiped overnight by macOS

The parsing here is the fragile part: twitch_jobs reads a human-formatted
table by position, so it is pinned against real scanner output.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import nightly_run
from nightly_run import clip_jobs, twitch_jobs

# Real output from find_recent_vods.py.
SCANNER_OUTPUT = """\
scanned 15 channel(s), 88 VOD(s) over 45 min — resolving upload times...
2 VOD(s) in the last 30h across 2 channel(s)

high   zellsis            Aug 31 12:11 PT   7.9h  https://www.twitch.tv/videos/2861791620
       CS2 with immi - 25% off subs? (BUY C9 BUNDLE)
high   ardiis             Aug 31 03:29 PT   4.3h  https://www.twitch.tv/videos/2861453674
       Ardiis The FourChin Teller| TL vs KC | EMEA Grand Final Watchparty
"""


class FakeRun:
    def __init__(self, stdout, returncode=0, stderr=""):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def test_twitch_jobs_are_parsed_as_login_and_vod_id(monkeypatch):
    monkeypatch.setattr(nightly_run, "run",
                        lambda *a, **k: FakeRun(SCANNER_OUTPUT))
    assert twitch_jobs(30) == ["zellsis:2861791620", "ardiis:2861453674"]


def test_title_lines_are_not_mistaken_for_vods(monkeypatch):
    """The scanner prints a title under each VOD; those lines have no URL."""
    monkeypatch.setattr(nightly_run, "run",
                        lambda *a, **k: FakeRun(SCANNER_OUTPUT))
    jobs = twitch_jobs(30)
    assert all(":" in j and j.split(":")[1].isdigit() for j in jobs)


def test_an_empty_scan_yields_no_jobs(monkeypatch):
    monkeypatch.setattr(nightly_run, "run", lambda *a, **k: FakeRun(
        "scanned 15 channel(s)\n0 VOD(s) in the last 30h\n"))
    assert twitch_jobs(30) == []


def test_a_clip_without_a_speaker_is_skipped(monkeypatch):
    """A clip whose title names nobody would be bylined wrongly.

    Skipping it is right: an unattributed card is a gap, a misattributed one
    puts words in someone's mouth.
    """
    listing = json.dumps([
        {"id": "a", "title": "FNS On MIBR", "speaker": "FNS",
         "channel": "AloneVal", "url": "https://www.youtube.com/watch?v=a"},
        {"id": "b", "title": "Every Champions winner ranked", "speaker": "",
         "channel": "AloneVal", "url": "https://www.youtube.com/watch?v=b"},
    ])
    monkeypatch.setattr(nightly_run, "run", lambda *a, **k: FakeRun(listing))
    jobs = clip_jobs(30, 8)
    assert [j["id"] for j in jobs] == ["a"]


def test_clip_topics_preempt_speaker_priority_and_interviews_are_excluded(
        monkeypatch):
    listing = json.dumps([
        {"id": "fns-low", "title": "FNS Watches a Pushup Challenge",
         "speaker": "FNS", "channel": "AloneVal", "uploadedTs": 9,
         "durationSeconds": 300, "url": "https://example.test/fns"},
        {"id": "tenz-topic", "title": "TenZ Gives Advice For Aspiring Pro Players",
         "speaker": "TenZ", "channel": "newsval", "uploadedTs": 1,
         "durationSeconds": 60, "url": "https://example.test/tenz"},
        # An interview by title is excluded wherever it comes from: a clip
        # where a host asks the questions risks bylining the host's words to
        # the guest. ALO Talks itself became a curated channel on 16
        # September, so the channel no longer does the excluding — the title
        # does.
        {"id": "interview", "title": "FNS Full Interview After Champions",
         "speaker": "FNS", "channel": "alotalksesports", "uploadedTs": 10,
         "durationSeconds": 1200, "url": "https://example.test/interview"},
        {"id": "offchannel", "title": "FNS Talks Roster Moves",
         "speaker": "FNS", "channel": "randomuploader", "uploadedTs": 11,
         "durationSeconds": 300, "url": "https://example.test/off"},
    ])
    monkeypatch.setattr(nightly_run, "run", lambda *a, **k: FakeRun(listing))

    jobs = clip_jobs(30, 8)
    assert [job["id"] for job in jobs] == ["tenz-topic", "fns-low"]


@pytest.mark.parametrize("title", [
    "FNS Full Interview After VCT Champions",
    "FNS Q&A: VCT Champions, NRG, and the New Meta",
])
def test_approved_channel_interview_and_qa_titles_are_excluded(
        monkeypatch, title):
    listing = json.dumps([
        {"id": "editorial", "title": "FNS On The VCT Champions Meta",
         "speaker": "FNS", "channel": "AloneVal", "uploadedTs": 10,
         "durationSeconds": 120, "url": "https://example.test/editorial"},
        {"id": "format", "title": title,
         "speaker": "FNS", "channel": "AloneVal", "uploadedTs": 11,
         "durationSeconds": 900, "url": "https://example.test/format"},
    ])
    monkeypatch.setattr(nightly_run, "run", lambda *a, **k: FakeRun(listing))

    assert [job["id"] for job in clip_jobs(30, 8)] == ["editorial"]


def test_equal_clip_topics_follow_the_exact_speaker_priority(monkeypatch):
    speakers = ["TenZ", "s0m", "Shanks", "johnqt", "Sliggy", "Zellsis", "FNS"]
    listing = json.dumps([
        {"id": speaker.lower(), "title": f"{speaker} on VCT Champions",
         "speaker": speaker, "channel": "AloneVal", "uploadedTs": index,
         "durationSeconds": 60, "url": f"https://example.test/{speaker}"}
        for index, speaker in enumerate(speakers)
    ])
    monkeypatch.setattr(nightly_run, "run", lambda *a, **k: FakeRun(listing))

    jobs = clip_jobs(30, 8)
    assert [job["speaker"] for job in jobs] == [
        "FNS", "Zellsis", "Sliggy", "johnqt", "Shanks", "s0m", "TenZ",
    ]


def test_malformed_clip_metadata_cannot_crash_sorting(monkeypatch):
    listing = json.dumps([
        {"id": "bad-ts", "title": "FNS On VCT Champions",
         "speaker": "FNS", "channel": "AloneVal", "uploadedTs": "unknown",
         "durationSeconds": None, "url": "https://example.test/bad-ts"},
        {"id": "bad-duration", "title": "TenZ On VCT Champions",
         "speaker": "TenZ", "channel": "newsval", "uploadedTs": None,
         "durationSeconds": [], "url": "https://example.test/bad-duration"},
    ])
    monkeypatch.setattr(nightly_run, "run", lambda *a, **k: FakeRun(listing))

    assert [job["id"] for job in clip_jobs(30, 8)] == [
        "bad-ts", "bad-duration",
    ]


def test_a_broken_listing_does_not_crash(monkeypatch):
    monkeypatch.setattr(nightly_run, "run", lambda *a, **k: FakeRun("not json"))
    assert clip_jobs(30, 8) == []


def test_an_empty_listing_is_safe(monkeypatch):
    monkeypatch.setattr(nightly_run, "run", lambda *a, **k: FakeRun(""))
    assert clip_jobs(30, 8) == []


def test_the_pipeline_is_called_with_the_right_output_flag():
    """--save-json failed ten videos identically before anyone read the log.

    The docstring explains that mistake by name, so the check looks at code
    lines only — the same trap as asserting a comment out of existence.
    """
    text = Path(nightly_run.__file__).read_text(encoding="utf-8")
    body = text.split('"""', 2)[-1]          # past the module docstring
    code = "\n".join(l for l in body.splitlines()
                     if not l.strip().startswith("#"))
    assert '"--output"' in code
    assert "--save-json" not in code


def test_nightly_posting_never_bypasses_verbatim_audit():
    text = Path(nightly_run.__file__).read_text(encoding="utf-8")
    assert '"--skip-audit"' not in text


def test_nightly_subprocess_timeout_fails_closed(monkeypatch):
    class TimedOut:
        pid = 424242
        returncode = -9

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["producer.py"], timeout or 1)

    proc = TimedOut()
    cleaned = []

    def old_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)

    monkeypatch.setattr(nightly_run.subprocess, "run", old_timeout)
    monkeypatch.setattr(nightly_run.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(
        nightly_run,
        "_stop_and_reap",
        lambda candidate: cleaned.append(candidate) or "",
        raising=False,
    )

    result = nightly_run.run([sys.executable, "producer.py"])
    assert result.returncode != 0
    assert cleaned == [proc]


def test_failed_clip_producer_cannot_publish_its_partial_file(monkeypatch, tmp_path):
    data = tmp_path / "batches"
    decks = tmp_path / "decks"
    data.mkdir()
    decks.mkdir()
    calls = []

    monkeypatch.setattr(nightly_run, "DATA", data)
    monkeypatch.setattr(nightly_run, "DECKS", decks)
    monkeypatch.setattr(nightly_run, "clip_jobs", lambda *a: [
        {"id": "new", "speaker": "FNS", "title": "new", "url": "https://example.test"}
    ])

    def fake_run(args, quiet=False):
        script = Path(str(args[1])).name
        calls.append(script)
        if script == "pipeline.py":
            Path(args[args.index("--output") + 1]).write_text('{"quotes": [{}]}')
            return FakeRun("", returncode=1, stderr="producer failed")
        raise AssertionError(f"unexpected step: {script}")

    monkeypatch.setattr(nightly_run, "run", fake_run)
    monkeypatch.setattr(sys, "argv", [
        "nightly_run.py", "--skip-twitch", "--tag", "partial",
    ])

    assert nightly_run.main() == 1
    assert calls == ["pipeline.py"]


def test_twitch_collection_uses_only_current_job_outputs(monkeypatch, tmp_path):
    data = tmp_path / "batches"
    decks = tmp_path / "decks"
    data.mkdir()
    decks.mkdir()
    historical = data / "c-fns-123.json"
    historical.write_text('{"quotes": [{}]}')
    calls = []

    monkeypatch.setattr(nightly_run, "DATA", data)
    monkeypatch.setattr(nightly_run, "DECKS", decks)
    monkeypatch.setattr(nightly_run, "WORK_DIR", data, raising=False)
    monkeypatch.setattr(nightly_run, "twitch_jobs", lambda *a: ["fns:123"])

    def fake_run(args, quiet=False):
        script = Path(str(args[1])).name
        calls.append(script)
        if script == "run_batch.py":
            return FakeRun("")
        raise AssertionError(f"historical file reached {script}")

    monkeypatch.setattr(nightly_run, "run", fake_run)
    monkeypatch.setattr(sys, "argv", [
        "nightly_run.py", "--skip-clips", "--tag", "current-only",
    ])

    assert nightly_run.main() == 1
    assert calls == ["run_batch.py"]
    assert not historical.exists()


def test_nightly_audits_enriched_artifact_before_render(monkeypatch, tmp_path):
    data = tmp_path / "batches"
    decks = tmp_path / "decks"
    data.mkdir()
    decks.mkdir()
    calls = []

    monkeypatch.setattr(nightly_run, "DATA", data)
    monkeypatch.setattr(nightly_run, "DECKS", decks)
    monkeypatch.setattr(nightly_run, "clip_jobs", lambda *a: [
        {"id": "new", "speaker": "FNS", "title": "new", "url": "https://example.test"}
    ])

    def fake_run(args, quiet=False):
        script = Path(str(args[1])).name
        calls.append([str(item) for item in args])
        if script == "pipeline.py":
            Path(args[args.index("--output") + 1]).write_text('{"quotes": [{}]}')
        elif script == "collect_batches.py":
            Path(args[args.index("--out") + 1]).write_text('{"quotes": [{}]}')
        elif script == "enrich_cards.py":
            Path(args[args.index("--out") + 1]).write_text('{"quotes": [{}]}')
        elif script == "verified_render.py":
            Path(args[args.index("--out") + 1]).write_text(
                '<article class="card"></article>', encoding="utf-8")
        return FakeRun("")

    monkeypatch.setattr(nightly_run, "run", fake_run)
    open_kwargs = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: open_kwargs.append(k) or FakeRun(""),
    )
    monkeypatch.setattr(sys, "argv", [
        "nightly_run.py", "--skip-twitch", "--tag", "audited",
    ])

    assert nightly_run.main() == 0
    scripts = [Path(call[1]).name for call in calls]
    assert scripts[-3:] == [
        "collect_batches.py",
        "enrich_cards.py",
        "verified_render.py",
    ]
    verified = calls[-1]
    assert "--transcripts-glob" in verified
    assert "/tmp/n-*.json" in verified
    assert "--transcript" in verified
    assert str(data / "audited-new.json") in verified
    assert open_kwargs and open_kwargs[0]["timeout"] == 30


def test_nightly_refuses_zero_card_render(monkeypatch, tmp_path):
    data = tmp_path / "batches"
    decks = tmp_path / "decks"
    data.mkdir()
    decks.mkdir()
    opened = []

    monkeypatch.setattr(nightly_run, "DATA", data)
    monkeypatch.setattr(nightly_run, "DECKS", decks)
    monkeypatch.setattr(
        nightly_run, "clip_jobs",
        lambda hours, limit: [
            {"id": "1", "url": "u", "speaker": "tester", "title": "test"}
        ],
    )

    def fake_run(args, quiet=False):
        script = Path(str(args[1])).name
        if script == "pipeline.py":
            Path(args[args.index("--output") + 1]).write_text(
                '{"quotes": [{}]}', encoding="utf-8")
        elif script == "collect_batches.py":
            Path(args[args.index("--out") + 1]).write_text(
                '{"quotes": [{}]}', encoding="utf-8")
        elif script == "enrich_cards.py":
            Path(args[args.index("--out") + 1]).write_text(
                '{"quotes": [{}]}', encoding="utf-8")
        elif script == "verified_render.py":
            Path(args[args.index("--out") + 1]).write_text(
                "<html>no cards</html>", encoding="utf-8")
        return FakeRun(0)

    monkeypatch.setattr(nightly_run, "run", fake_run)
    monkeypatch.setattr(
        nightly_run.subprocess, "run",
        lambda args, **kwargs: opened.append(args) or FakeRun(0),
    )
    monkeypatch.setattr(
        sys, "argv",
        ["nightly_run.py", "--skip-twitch", "--tag", "empty"],
    )

    assert nightly_run.main() == 1
    assert opened == []


def test_collection_failure_cannot_open_a_stale_deck(monkeypatch, tmp_path):
    data = tmp_path / "batches"
    decks = tmp_path / "decks"
    data.mkdir()
    decks.mkdir()
    tag = "failed"
    (data / f"{tag}.json").write_text('{"quotes": [{"old": true}]}')
    (data / f"{tag}-full.json").write_text('{"quotes": [{"old": true}]}')
    stale_deck = decks / f"{tag}.html"
    stale_deck.write_text("stale")

    monkeypatch.setattr(nightly_run, "DATA", data)
    monkeypatch.setattr(nightly_run, "DECKS", decks)
    monkeypatch.setattr(nightly_run, "clip_jobs", lambda *a: [
        {"id": "new", "speaker": "FNS", "title": "new", "url": "https://example.test"}
    ])

    def fake_run(args, quiet=False):
        script = Path(str(args[1])).name
        if script == "pipeline.py":
            Path(args[args.index("--output") + 1]).write_text('{"quotes": [{}]}')
            return FakeRun("")
        if script == "collect_batches.py":
            return FakeRun("", returncode=1, stderr="audit failed")
        raise AssertionError(f"unexpected step: {script}")

    opened = []
    monkeypatch.setattr(nightly_run, "run", fake_run)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: opened.append(a) or FakeRun(""))
    monkeypatch.setattr(sys, "argv", [
        "nightly_run.py", "--skip-twitch", "--tag", tag,
    ])

    assert nightly_run.main() == 1
    assert opened == []
    assert stale_deck.read_text(encoding="utf-8") == "stale"


# --deliver-only: the morning after a failed build, the cards are already on
# disk and the deck is late. Publishing them must not wait on an hour of fresh
# transcription. On 20 September the 05:30 build failed the audit and this is
# how the day's deck was published at 10:40.

def test_deliver_only_publishes_without_running_the_night(monkeypatch, tmp_path):
    import nightly

    deck = tmp_path / "sep20.html"
    deck.write_text("<article class='card'></article>", encoding="utf-8")
    calls: list[str] = []

    monkeypatch.setattr(nightly, "prepare_dirs", lambda: calls.append("dirs"))
    monkeypatch.setattr(nightly, "pull_state", lambda: calls.append("pull"))
    monkeypatch.setattr(nightly, "push_state", lambda: calls.append("push"))
    monkeypatch.setattr(nightly, "publish",
                        lambda path, *, built_at: {"deck": str(path)})
    monkeypatch.setattr(nightly.lw, "load_state", lambda: {})
    monkeypatch.setattr(
        nightly.lw, "deliver",
        lambda state, force=False, window_hours=None:
            calls.append(f"deliver force={force} window={window_hours}") or deck)
    for never in ("run_orchestration_cycle", "TwitchClient"):
        monkeypatch.setattr(
            nightly.lw, never,
            lambda *a, **k: pytest.fail(f"{never} must not run"))
    monkeypatch.setattr(
        nightly, "drain_everything",
        lambda *a, **k: pytest.fail("the night's queue must not run"))

    summary = nightly.run(deliver_only=True)

    assert summary["published"] is True
    assert summary["mode"] == "deliver-only"
    assert calls == ["dirs", "pull", "deliver force=True window=24.0", "push"]


def test_deliver_only_looks_past_the_last_delivery(monkeypatch, tmp_path):
    """A rebuild must carry the whole night, not just what arrived since the deck went out."""
    import nightly

    deck = tmp_path / "sep20.html"
    deck.write_text("<article class='card'></article>", encoding="utf-8")
    seen: dict = {}

    monkeypatch.setattr(nightly, "prepare_dirs", lambda: None)
    monkeypatch.setattr(nightly, "pull_state", lambda: None)
    monkeypatch.setattr(nightly, "push_state", lambda: None)
    monkeypatch.setattr(nightly, "publish", lambda path, *, built_at: {})
    monkeypatch.setattr(nightly.lw, "load_state", lambda: {})

    def deliver(state, force=False, window_hours=None):
        seen["force"], seen["window"] = force, window_hours
        return deck

    monkeypatch.setattr(nightly.lw, "deliver", deliver)
    nightly.run(deliver_only=True)
    assert seen["force"] is True
    assert seen["window"] == nightly.DELIVER_ONLY_WINDOW_HOURS == 24
