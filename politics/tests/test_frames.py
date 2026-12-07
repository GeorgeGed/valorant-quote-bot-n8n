"""Stills from the episode's own video. Hermetic: no test can reach YouTube or run ffmpeg."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from politics import frames  # noqa: E402
from politics.models import Episode, Turn  # noqa: E402


@pytest.fixture(autouse=True)
def nothing_external(monkeypatch, tmp_path):
    def refuse(*args, **kwargs):
        raise AssertionError(f"a test tried to run a process: {args}")

    monkeypatch.setattr(frames.subprocess, "run", refuse)
    monkeypatch.setattr(frames, "DATA", tmp_path)


def ep(**overrides):
    fields = dict(id="grand-jury-abc", feed="grand-jury", show="Le Grand Jury (RTL)", title="Le Grand Jury de Natacha Polony",
                  published="2026-11-01", lang="fr", page_url="https://example.test", media_url="https://cdn.example.test/a.mp3",
                  seconds=3216, audio_path="/tmp/a.mp3")
    fields.update(overrides)
    return Episode(**fields)


def row(video="good", title="Le Grand Jury de Natacha Polony | intégrale", uploaded="20261101", duration=3185):
    return {"id": video, "title": title, "upload_date": uploaded, "duration": duration}


# ---- which upload is this programme ------------------------------------------

def test_the_real_upload_is_accepted():
    assert frames.match_video([row()], "polony", "2026-11-01", 3216) == "good"


@pytest.mark.parametrize("bad", [
    {"title": "Le Grand Jury de Jean-Noël Barrot"},
    {"uploaded": "20261105"},
    {"uploaded": "20261027"},
    {"duration": 3216 * 1.11},
    {"duration": 3216 * 0.89},
    {"duration": None},
    {"uploaded": None},
    {"title": None},
])
def test_an_upload_failing_any_check_is_refused(bad):
    assert frames.match_video([row(**bad)], "polony", "2026-11-01", 3216) == ""


@pytest.mark.parametrize("fits", [{"uploaded": "20261104"}, {"uploaded": "20261029"}, {"duration": 3216 * 1.099}, {"duration": 3216 * 0.901}])
def test_the_limits_themselves_are_inside(fits):
    assert frames.match_video([row(**fits)], "polony", "2026-11-01", 3216) == "good"


def test_the_closest_length_wins():
    rows = [row("live", duration=3400), row("whole", duration=3200)]
    assert frames.match_video(rows, "polony", "2026-11-01", 3216) == "whole"


def test_accents_and_case_do_not_hide_a_surname():
    assert frames.match_video([row(title="GRAND JURY - Jean-Noel BARROT")], "barrot", "2026-11-01", 3216) == "good"


def test_a_lookup_with_nothing_to_compare_finds_nothing():
    assert frames.match_video([row()], "polony", "not a date", 3216) == ""
    assert frames.match_video([row()], "polony", "2026-11-01", 0) == ""
    assert frames.match_video([row()], "", "2026-11-01", 3216) == ""


def test_the_lookup_tries_the_title_then_the_show_and_name(monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(frames, "_search", lambda query: asked.append(query) or ([row()] if len(asked) == 2 else []))
    assert frames.video_for(ep(), "Natacha Polony") == "good"
    assert asked == ["Le Grand Jury de Natacha Polony", "Le Grand Jury Natacha Polony"]


def test_a_found_upload_is_cached(monkeypatch):
    monkeypatch.setattr(frames, "_search", lambda query: [row()])
    frames.video_for(ep(), "Natacha Polony")
    monkeypatch.setattr(frames, "_search", lambda query: pytest.fail("the lookup was not cached"))
    assert frames.video_for(ep(), "Natacha Polony") == "good"


def test_a_miss_is_remembered_for_a_day_then_asked_again(monkeypatch):
    monkeypatch.setattr(frames, "_search", lambda query: [])
    assert frames.video_for(ep(), "Natacha Polony") == ""
    monkeypatch.setattr(frames, "_search", lambda query: pytest.fail("a fresh miss was not cached"))
    assert frames.video_for(ep(), "Natacha Polony") == ""
    path = frames._lookup_path("grand-jury-abc")
    saved = json.loads(path.read_text())
    saved["at"] = time.time() - frames.DAY_SECONDS - 5
    path.write_text(json.dumps(saved))
    monkeypatch.setattr(frames, "_search", lambda query: [row()])
    assert frames.video_for(ep(), "Natacha Polony") == "good"


def test_the_search_survives_one_bad_result_and_keeps_keys_out(monkeypatch):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"], seen["env"] = argv, kwargs["env"]
        out = json.dumps({**row(), "extra": 1}) + "\nnot json\n"
        return SimpleNamespace(stdout=out, returncode=1)

    monkeypatch.setattr(frames.subprocess, "run", run)
    monkeypatch.setenv("FLICKR_API_KEY", "x")
    monkeypatch.setenv("OPENAI_API_KEY", "y")
    found = frames._search("Natacha Polony")
    assert [r["id"] for r in found] == ["good"] and set(found[0]) == {"id", "title", "upload_date", "duration"}
    assert seen["argv"][:5] == ["uvx", "--quiet", "--from", "yt-dlp[default]", "yt-dlp"]
    assert seen["argv"][-1] == f"ytsearch{frames.SEARCH_RESULTS}:Natacha Polony"
    assert "FLICKR_API_KEY" not in seen["env"] and "OPENAI_API_KEY" not in seen["env"]


def test_a_search_that_cannot_run_finds_nothing(monkeypatch):
    def run(*a, **k):
        raise OSError("no uvx")

    monkeypatch.setattr(frames.subprocess, "run", run)
    assert frames._search("x") == []


# ---- lining the audio up -----------------------------------------------------

def speech(seconds, seed=1):
    """A loudness track that never repeats, at the envelope's rate."""
    return np.random.default_rng(seed).normal(5.0, 1.0, int(seconds * frames.ENVELOPE_RATE)).astype(np.float32)


def test_the_envelope_is_one_reading_per_hop():
    samples = np.ones(frames.PCM_RATE * 3, dtype=np.float32) * 100
    out = frames.envelope(samples)
    assert len(out) == 3 * frames.ENVELOPE_RATE
    assert out[0] == pytest.approx(np.log1p(100.0))
    assert len(frames.envelope(np.zeros(3, dtype=np.float32))) == 0


def test_a_piece_is_found_where_it_really_is():
    whole = speech(600)
    at, peak, runner = frames.locate(whole[2000:3800], whole)
    assert at == pytest.approx(100.0)
    assert peak == pytest.approx(1.0, abs=1e-3) and runner < 0.5


def test_loudness_alone_does_not_win_the_match():
    whole = speech(600)
    whole[:400] += 40  # a blast at the start of the video
    assert frames.locate(whole[2000:3800], whole)[0] == pytest.approx(100.0)


def test_a_flat_piece_cannot_be_placed():
    assert frames.locate(np.ones(1800, dtype=np.float32), speech(600)) is None
    assert frames.locate(speech(90), speech(60)) is None


def test_a_pre_roll_ad_is_measured_as_a_negative_offset():
    video = speech(1200)
    podcast = np.concatenate((speech(30, seed=9), video))
    assert frames.window_offset(podcast, video, 500, 530) == pytest.approx(-30.0, abs=0.06)


def test_each_side_of_a_mid_roll_ad_gets_its_own_offset():
    video = speech(1200)
    podcast = np.concatenate((video[: 400 * frames.ENVELOPE_RATE], speech(60, seed=9), video[400 * frames.ENVELOPE_RATE :]))
    assert frames.window_offset(podcast, video, 200, 230) == pytest.approx(0.0, abs=0.06)
    assert frames.window_offset(podcast, video, 800, 830) == pytest.approx(-60.0, abs=0.06)


def test_unrelated_audio_has_no_clear_peak():
    assert frames.window_offset(speech(1200, seed=2), speech(1200, seed=3), 500, 530) is None


def test_a_repeating_pattern_has_no_clear_peak():
    # The best position is right, and so is the one a loop later.
    loop = speech(100)
    whole = np.concatenate([loop] * 8)
    assert frames.window_offset(whole, whole, 300, 330) is None


def test_a_piece_too_short_to_trust_is_skipped():
    video = speech(1200)
    assert frames.window_offset(video[: 40 * frames.ENVELOPE_RATE], video, 5, 20) is None


def test_with_no_podcast_audio_the_given_offset_is_applied():
    assert frames._placed_spans("v", [(5.0, 35.0), (100.0, 130.0)], -10.0, None) == [(0.0, 25.0), (90.0, 120.0)]


def test_every_window_is_measured_and_an_unclear_one_is_dropped(monkeypatch):
    monkeypatch.setattr(frames, "_video_audio", lambda video: Path("/x/audio.webm"))
    monkeypatch.setattr(frames, "_pcm", lambda path: np.zeros(8000, dtype=np.float32))
    answers = {100.0: -30.0, 200.0: None, 300.0: -90.0}
    monkeypatch.setattr(frames, "window_offset", lambda a, v, start, end: answers[start])
    spans = [(100.0, 130.0), (200.0, 230.0), (300.0, 330.0)]
    assert frames._placed_spans("v", spans, 0.0, "/x/a.mp3") == [(70.0, 100.0), (210.0, 240.0)]


def test_no_audio_from_the_video_means_no_windows(monkeypatch):
    monkeypatch.setattr(frames, "_video_audio", lambda video: None)
    assert frames._placed_spans("v", [(100.0, 130.0)], 0.0, "/x/a.mp3") == []


def test_undecodable_audio_means_no_windows(monkeypatch):
    def broken(path):
        raise frames.subprocess.CalledProcessError(1, "ffmpeg")

    monkeypatch.setattr(frames, "_video_audio", lambda video: Path("/x/audio.webm"))
    monkeypatch.setattr(frames, "_pcm", broken)
    assert frames._placed_spans("v", [(100.0, 130.0)], 0.0, "/x/a.mp3") == []


def test_the_upload_audio_is_fetched_once_and_a_partial_is_ignored(monkeypatch, tmp_path):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert "FLICKR_API_KEY" not in kwargs["env"]
        (tmp_path / "photos" / "_stills" / "abc" / "audio.m4a").write_bytes(b"x")
        return SimpleNamespace(stdout="", returncode=0)

    home = tmp_path / "photos" / "_stills" / "abc"
    home.mkdir(parents=True)
    (home / "audio.m4a.part").write_bytes(b"half")
    monkeypatch.setattr(frames.subprocess, "run", run)
    monkeypatch.setenv("FLICKR_API_KEY", "x")
    assert frames._video_audio("abc").name == "audio.m4a"
    assert frames._video_audio("abc").name == "audio.m4a"
    assert len(calls) == 1


# ---- choosing frames ---------------------------------------------------------

def test_youtube_id():
    assert frames.youtube_id("https://www.youtube.com/watch?v=JcDtAVSC7xo") == "JcDtAVSC7xo"
    assert frames.youtube_id("https://cdn.example.test/a.mp3") == ""


def test_spans_are_the_speakers_own_long_turns():
    turns = [Turn("SPK_1", 0, 60), Turn("SPK_0", 100, 110), Turn("SPK_0", 200, 260), Turn("SPK_0", 300, 320)]
    assert frames.spans_for(turns, "SPK_0") == [(215.0, 245.0), (300, 320)]


def _frame(mouth=10.0, sharp=100.0, x=500.0, name="p", w=200.0, frontal=True):
    face = frames.faces.Face(x=x, y=100.0, w=w, h=w * 1.2, score=0.9, eyes_y=150.0, sharpness=sharp)
    return {"path": Path(name), "face": face, "mouth": mouth, "sharp": sharp, "frontal": frontal}


def test_a_shot_breaks_on_a_gap_and_on_a_jump():
    steady = [_frame() for _ in range(frames.MIN_SHOT_FRAMES)]
    moved = [_frame(x=900.0) for _ in range(frames.MIN_SHOT_FRAMES)]
    assert len(frames.shots_of([*steady, None, *steady])) == 2
    assert len(frames.shots_of([*steady, *moved])) == 2
    assert frames.shots_of(steady[:-1]) == []


def test_a_camera_cut_to_someone_at_the_same_spot_breaks_the_shot():
    # Measured on the Grand Jury video: a silent listener at width 270 was merged with
    # the speaker at width 170 and read as talking, because she stood at the same x.
    listener = [_frame(mouth=m, w=270.0) for m in (30.0, 30.1, 30.0, 30.2, 30.1) * 3]
    speaker = [_frame(mouth=m, w=170.0) for m in (20.0, 32.0, 21.0, 35.0, 22.0) * 3]
    shots = frames.shots_of([*listener, *speaker])
    assert len(shots) == 2
    assert not frames.is_talking(shots[0]) and frames.is_talking(shots[1])


def test_a_small_change_of_size_is_the_same_shot():
    sizes = (200, 215, 205, 190, 200, 210) * 3
    assert len(frames.shots_of([_frame(w=w) for w in sizes])) == 1


def test_a_turned_head_continues_a_shot_but_is_never_the_still():
    shot = [_frame(mouth=m, frontal=False, name=f"t{i}") for i, m in enumerate((8.0, 20.0, 9.0, 22.0) * 4)]
    shot += [_frame(mouth=m, sharp=150.0, name=f"f{i}") for i, m in enumerate((12.0, 30.0))]
    assert len(frames.shots_of(shot)) == 1
    best = frames.best_of_shot(shot)
    assert best["frontal"] is True and best["path"] == Path("f0")


def test_a_shot_with_no_frontal_frame_gives_no_still():
    assert frames.best_of_shot([_frame(frontal=False) for _ in range(6)]) is None


def test_only_a_moving_mouth_counts_as_talking():
    assert frames.is_talking([_frame(mouth=m) for m in (10, 20, 10, 22, 12, 24)])
    assert not frames.is_talking([_frame(mouth=m) for m in (10, 10.5, 10, 10.4, 10.1, 10)])


def test_the_chosen_frame_is_the_calmest_of_the_sharper_half():
    shot = [_frame(mouth=5, sharp=10, name="blurred"), _frame(mouth=7, sharp=50, name="soft"),
            _frame(mouth=9, sharp=200, name="calm"), _frame(mouth=30, sharp=300, name="open")]
    assert frames.best_of_shot(shot)["path"] == Path("calm")


@pytest.fixture
def video_world(monkeypatch, tmp_path):
    """Two windows, each with one steady talking shot, cards drawn as different noise."""
    log = {"downloads": [], "cards": 0}

    def sections(video, spans, work):
        log["downloads"].append(list(spans))
        return [(Path(f"c{i}"), start) for i, (start, _) in enumerate(spans)]

    def frames_of(clip, work, stem):
        return [work / f"{stem}-{i}.jpg" for i in range(frames.MIN_SHOT_FRAMES + 2)]

    def read(path):
        index = int(path.stem.split("-")[1])
        mouths = (8, 22, 24, 26, 28, 30, 32, 34)
        return {**_frame(mouth=mouths[index % 8], sharp=100.0 + index, name=str(path)), "path": path}

    def card(frame, dest):
        log["cards"] += 1
        rng = np.random.default_rng(log["cards"])
        Image.fromarray(rng.integers(0, 255, (140, 100, 3), dtype=np.uint8), "RGB").resize((1000, 1400)).save(dest, "JPEG")
        return True

    monkeypatch.setattr(frames.faces, "available", lambda: True)
    monkeypatch.setattr(frames, "_download_sections", sections)
    monkeypatch.setattr(frames, "_frames_of", frames_of)
    monkeypatch.setattr(frames, "read_frame", read)
    monkeypatch.setattr(frames, "make_card", card)
    return log


TURNS = [Turn("SPK_0", 100, 130), Turn("SPK_0", 500, 530), Turn("SPK_1", 600, 660)]


def test_a_still_links_to_the_moment_in_the_video(video_world):
    out = frames.stills_for("abcdefghijk", TURNS, "SPK_0", n=2, offset=-30.0)
    assert video_world["downloads"] == [[(70.0, 100.0), (470.0, 500.0)]]
    assert len(out) == 2
    for still in out:
        moment = int(still["source"].rsplit("t=", 1)[1].rstrip("s"))
        assert 70 <= moment <= 100 or 470 <= moment <= 500
        assert still["still"] is True and still["licence"] == "video still" and Path(still["path"]).exists()


def test_a_second_ask_uses_the_saved_stills(video_world):
    first = frames.stills_for("abcdefghijk", TURNS, "SPK_0", n=2)
    second = frames.stills_for("abcdefghijk", TURNS, "SPK_0", n=2)
    assert first == second and len(video_world["downloads"]) == 1


def test_different_windows_are_not_served_the_old_stills(video_world):
    frames.stills_for("abcdefghijk", TURNS, "SPK_0", n=2)
    frames.stills_for("abcdefghijk", TURNS, "SPK_0", n=2, offset=-30.0)
    assert len(video_world["downloads"]) == 2


def test_a_still_like_an_avoided_photo_is_left_out(video_world):
    first = frames.stills_for("abcdefghijk", TURNS, "SPK_0", n=2)
    again = frames.stills_for("abcdefghijk", TURNS, "SPK_0", n=2, avoid=[Path(first[0]["path"])])
    assert [s["path"] for s in again] == [first[1]["path"]]


def test_no_detector_or_no_video_means_no_stills(video_world, monkeypatch):
    assert frames.stills_for("", TURNS, "SPK_0") == []
    monkeypatch.setattr(frames.faces, "available", lambda: False)
    assert frames.stills_for("abcdefghijk", TURNS, "SPK_0") == []


def test_no_windows_means_no_stills_and_no_download(video_world):
    assert frames.stills_for("abcdefghijk", [Turn("SPK_1", 0, 60)], "SPK_0") == []
    assert video_world["downloads"] == []


def test_a_listener_who_never_talks_gives_no_still(video_world, monkeypatch):
    def still_face(path):
        return {**_frame(mouth=10.0, name=str(path)), "path": path}

    monkeypatch.setattr(frames, "read_frame", still_face)
    assert frames.stills_for("abcdefghijk", TURNS, "SPK_0") == []


def test_a_still_must_be_well_below_this_persons_own_talking_mouth(video_world, monkeypatch):
    # Every best-of-shot frame sits at the speaker's own mid-speech level: nothing is closed.
    def always_speaking(path):
        index = int(path.stem.split("-")[1])
        return {**_frame(mouth=[30.0, 34.0][index % 2], sharp=100.0 + index, name=str(path)), "path": path}

    monkeypatch.setattr(frames, "read_frame", always_speaking)
    assert frames.stills_for("abcdefghijk", TURNS, "SPK_0") == []


def test_audio_given_goes_through_the_measured_windows(video_world, monkeypatch):
    seen = {}

    def placed(video, spans, offset, audio):
        seen["audio"] = audio
        return [(70.0, 100.0)]

    monkeypatch.setattr(frames, "_placed_spans", placed)
    frames.stills_for("abcdefghijk", TURNS, "SPK_0", n=1, audio="/x/a.mp3")
    assert seen["audio"] == "/x/a.mp3" and video_world["downloads"] == [[(70.0, 100.0)]]
