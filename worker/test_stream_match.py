"""The stream match credits a compilation's stretch only to the one streamer whose own VOD holds it."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

WORKER = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKER))

import stream_match as sm  # noqa: E402

OWN = ("honestly I think this roster is the best one they have had in years and I would bet on them "
       "to win the whole thing next split no doubt about it at all my friend").split()
CASTERS = ("and the spike goes down on b site with nine seconds left on the clock as the "
           "retake comes in from heaven and market").split()
# The VOD id window is counted back from the newest VOD held, taken as now, so the uploads here are today's.
TODAY = datetime.now(timezone.utc).strftime("%Y%m%d")
NOISE = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor".split()


def words(tokens, start=0.0):
    return [{"text": t, "start": start + i * 0.4, "end": start + i * 0.4 + 0.3} for i, t in enumerate(tokens)]


def write(path: Path, tokens, start=0.0):
    path.write_text(json.dumps({"words": words(tokens, start)}))


def work_dir(tmp_path: Path) -> Path:
    # alpha watched the match and said OWN; beta watched the same match (the casters are on both).
    write(tmp_path / "n-alpha-2960000000.json", NOISE + CASTERS + NOISE + OWN + NOISE, start=3600)
    write(tmp_path / "n-beta-2960000500.json", NOISE * 2 + CASTERS + NOISE)
    return tmp_path


def test_credits_the_one_vod_and_not_the_broadcast(tmp_path):
    work = work_dir(tmp_path)
    comp = words(CASTERS + OWN + NOISE)
    res = sm.match(comp, work, TODAY, "comp1")
    assert [s["login"] for s in res["segments"]] == ["alpha"]
    seg = res["segments"][0]
    text = [w["text"] for w in comp[seg["a"][0]:seg["a"][1]]]
    assert text[0] == "honestly" and "spike" not in text
    assert res["shared"] > 0
    assert seg["vod"] == "2960000000" and seg["vodAt"] >= 3600
    assert "alpha's own Twitch VOD 2960000000" in sm.note(seg)


def test_no_first_person_no_credit(tmp_path):
    third = [t for t in OWN if t.lower() not in ("i", "my")]
    write(tmp_path / "n-alpha-2960000000.json", NOISE + third + NOISE)
    res = sm.match(words(third), tmp_path, TODAY, "comp2")
    assert res["segments"] == []


def test_excluded_streamers_are_never_credited(tmp_path):
    write(tmp_path / "n-s0mcs-2960000000.json", NOISE + OWN + NOISE)
    assert sm.match(words(OWN), tmp_path, TODAY, "comp3")["segments"] == []


def test_another_video_holding_the_words_credits_nobody(tmp_path):
    work = work_dir(tmp_path)
    write(work / "n-clip-interview1.json", OWN)  # the words are a video playing on his stream
    assert sm.match(words(OWN), work, TODAY, "comp4")["segments"] == []
    # ...unless that video is the compilation being matched itself
    assert sm.match(words(OWN), work, TODAY, "interview1")["segments"]


def test_vod_outside_the_window_is_not_read(tmp_path):
    write(tmp_path / "n-alpha-2900000000.json", NOISE + OWN + NOISE)    # months older
    write(tmp_path / "n-gamma-2960000000.json", NOISE)                  # sets "now"
    assert sm.match(words(OWN), tmp_path, TODAY, "comp5")["segments"] == []


def test_shared_words_flags_the_casters_only(tmp_path):
    work = work_dir(tmp_path)
    comp = words(CASTERS + OWN)
    flags = sm.shared_words(comp, work, TODAY, "clip9", lambda login: login == "alpha")
    n = len(CASTERS)
    assert all(flags[:n - sm.N + 1]) and not any(flags[n + sm.N:])
