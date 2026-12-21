"""board/vodcheck.py: each Twitch card's VOD time checked against the stream audio (18 Dec 2026).

No network and no whisper: a fake VOD says each quote at a set time, the fake downloader hands
back the window asked for, and the fake transcriber hears the words said in it, except where a
test makes it deaf.
"""
import copy
import importlib.util
import threading
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("vodcheck", Path(__file__).with_name("vodcheck.py"))
vodcheck = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vodcheck)

Q1 = "What do you think of the Team Liquid roster? It's good, man. It can get top four."
Q2 = "I got no idea really, I feel like I don't feel super confident in one team either way."
Q3 = "And now they're going to their map of Lotus and they look kind of shaky on it."
Q6 = "It looked like it was a rough start but the stabilization here feels almost characteristic."
FILL = ["la", "da", "dee", "dum"]   # chatter that never matches a quote


def timeline(quotes: dict[float, str], end: float = 4000.0) -> list[tuple[float, str]]:
    """A VOD's speech: filler every half second, and each quote said from its time on."""
    spans = [(t, t + 0.4 * len(q.split())) for t, q in quotes.items()]
    out = [(i * 0.5, FILL[i % 4]) for i in range(int(end * 2))
           if not any(a - 1 <= i * 0.5 <= b + 1 for a, b in spans)]
    for t, q in quotes.items():
        out += [(t + 0.4 * i, w) for i, w in enumerate(q.split())]
    return sorted(out)


class FakeVod:
    def __init__(self, speech: dict[str, list], deaf=None):
        self.speech, self.deaf = speech, deaf or (lambda model, lo, hi, t: False)
        self.fetches: list[tuple[str, int, int]] = []
        self.heard: list[tuple[str, int]] = []
        self.lock = threading.Lock()

    def fetch(self, vod, lo, hi, timeout):
        with self.lock:
            self.fetches.append((vod, lo, hi))
        return (vod, lo, hi)

    def hear(self, wavs, timeout, model):
        with self.lock:
            self.heard.append((model, len(wavs)))
        return [[(t - lo, w) for t, w in self.speech.get(vod, [])
                 if lo <= t <= hi and not self.deaf(model, lo, hi, t)] for vod, lo, hi in wavs]


def card(n, at, quote, vod="111", **kw):
    return {"n": n, "id": f"id{n}", "speaker": "sliggytv", "vod": f"https://www.twitch.tv/videos/{vod}",
            "text": f'🎙️ Sliggy 🇬🇧 on things:\n\n"{quote}"\n\n[Sliggy Stream, Dec 17]',
            "at": at, "alive": True, "notes": [], **kw}


def run(rows, vod, tmp_path=None, **kw):
    kw.setdefault("log", lambda msg: None)
    return vodcheck.check(rows, fetch=vod.fetch, hear=vod.hear, today="2026-12-18",
                          cache=(tmp_path / "vodcheck.json") if tmp_path else None, **kw)


# ---------------------------------------------------------------- words

def test_the_opening_is_the_quote_up_to_its_first_cut():
    text = '🎙️ Tarik 🇺🇸 on "the" era:\n\n"LOUD with aspas and Less... that team was unreal."\n\n[Tarik Stream]'
    assert vodcheck.opening(text) == ["loud", "with", "aspas", "and", "less"]
    assert vodcheck.opening('“It’s four rounds… and more”') == ["its", "4", "rounds"]
    assert vodcheck.opening("no quote marks here") == []


def test_a_word_heard_a_little_differently_still_counts():
    said = "kix is one of the best harbours you've got and then you've got kachow"
    heard = [(100 + 0.4 * i, w) for i, w in
             enumerate(vodcheck.tokens("kicks is 1 of the best harbors youve got and then youve got"))]
    m = vodcheck.locate(vodcheck.tokens(said)[:12], heard)
    assert m.score >= 0.9
    assert m.start == pytest.approx(100.4 - 0.3)   # "kicks" misheard; timed back from "is"


def test_a_match_missing_its_first_words_is_timed_from_where_the_quote_resumes():
    """Whisper heard #40 on 18 Dec from its sixth word: a stray "I" must not set the start."""
    opening = vodcheck.tokens("I got no idea really, I feel like I don't feel super confident")[:12]
    late = [(200 + 0.4 * i, w) for i, w in enumerate(vodcheck.tokens("I feel like I don't feel super confident in one team"))]
    m = vodcheck.locate(opening, late)
    assert m.first == 6 and m.start == pytest.approx(200.4 - 0.3 * 6)
    full = [(100 + 0.4 * i, w) for i, w in enumerate(opening)]
    assert vodcheck.locate(opening, full) == vodcheck.Match(1.0, 100.0, 0)


# ---------------------------------------------------------------- moving a card

def test_a_card_heard_at_its_time_is_left_alone(tmp_path):
    rows = [card(1, 1000, Q1)]
    run(rows, FakeVod({"111": timeline({1000: Q1})}), tmp_path)
    assert rows[0]["at"] == 1000 and rows[0]["atCheck"] == "ok"
    assert rows[0]["notes"] == [] and "deckAt" not in rows[0]


def test_a_card_three_minutes_early_moves_to_two_seconds_before_its_first_word(tmp_path):
    """Sliggy's Team Liquid card said 2:13:24 and he says it at 2:16:24."""
    rows = [card(1, 8004, Q1)]
    run(rows, FakeVod({"111": timeline({8184: Q1}, end=9000)}), tmp_path)
    assert rows[0]["at"] == 8182 and rows[0]["deckAt"] == 8004 and rows[0]["atCheck"] == "moved"
    assert rows[0]["notes"] == ["VOD time moved +2:58 after checking the stream audio (deck said 2:13:24)"]


def test_the_cards_after_a_moved_one_are_heard_at_its_offset_first():
    rows = [card(1, 1000, Q1), card(2, 1400, Q2), card(3, 1800, Q3)]
    vod = FakeVod({"111": timeline({1180: Q1, 1580: Q2, 1980: Q3})})
    run(rows, vod)
    assert [r["at"] for r in rows] == [1178, 1578, 1978]
    # the first is searched for (first look, own time, one search window, the check);
    # the other two cost their first look and one listen at the offset
    assert len(vod.fetches) == 4 + 2 + 2


def test_an_offset_missed_in_one_window_is_heard_in_another():
    deaf = lambda model, lo, hi, t: model == "sure" and lo == 1570 and 1580 <= t <= 1590  # noqa: E731
    rows = [card(1, 1000, Q1), card(2, 1400, Q2)]
    vod = FakeVod({"111": timeline({1180: Q1, 1580: Q2})}, deaf)
    run(rows, vod)
    assert [r["at"] for r in rows] == [1178, 1578]
    assert ("111", 1570, 1600) in vod.fetches and ("111", 1540, 1600) in vod.fetches
    assert not any(lo <= 1400 < hi for _, lo, hi in vod.fetches[2:])   # its own time was never heard again


def test_a_late_timed_match_at_a_known_offset_starts_where_the_offset_puts_it():
    search = vodcheck.Search(None, None, ("fast", "sure"), end=1e9)
    lead = vodcheck.Card(card(54, 9614, Q1))
    lead.done("moved", match=vodcheck.Match(1.0, 9795.0))
    search.record(lead)
    c = vodcheck.Card(card(40, 12004, Q2))
    search.moved(c, vodcheck.Match(0.67, 12189.0, first=6))
    assert c.result["start"] == 12004 + 181


def test_a_right_card_the_first_look_misses_is_not_moved():
    """zikzlol's #45 that night was right and failed an 80 s check. Here the short first look
    misses it and the quote is said again five minutes later."""
    deaf = lambda model, lo, hi, t: model == "fast" and hi - lo <= 30 and 1000 <= t <= 1010  # noqa: E731
    rows = [card(45, 1000, Q6)]
    run(rows, FakeVod({"111": timeline({1000: Q6, 1300: Q6})}, deaf))
    assert rows[0]["at"] == 1000 and rows[0]["atCheck"] == "ok" and rows[0]["notes"] == []


def test_the_larger_model_has_the_last_word_at_a_cards_own_time():
    deaf = lambda model, lo, hi, t: model == "fast" and 1000 <= t <= 1010  # noqa: E731
    rows = [card(45, 1000, Q6)]
    vod = FakeVod({"111": timeline({1000: Q6, 1300: Q6})}, deaf)
    run(rows, vod)
    assert rows[0]["at"] == 1000 and rows[0]["atCheck"] == "ok"
    assert ("sure", 1) in vod.heard


def test_a_card_a_later_card_vouches_for_is_never_searched_for():
    """Card 2 is heard at its own time, so no audio was lost before it; card 1 can only be
    unheard, not late, even with its words said again later on."""
    deaf = lambda model, lo, hi, t: 1000 <= t <= 1010  # noqa: E731
    rows = [card(1, 1000, Q6), card(2, 1500, Q2)]
    vod = FakeVod({"111": timeline({1000: Q6, 1200: Q6, 1500: Q2})}, deaf)
    run(rows, vod)
    assert rows[0]["at"] == 1000 and rows[0]["atCheck"] == "unconfirmed"
    assert rows[0]["notes"] == ["VOD time not confirmed: quote not heard in the stream audio 0:16:10-0:17:40"]
    assert rows[1]["atCheck"] == "ok"
    assert max(hi for _, _, hi in vod.fetches if hi < 1490) == 1060   # nothing past its own look


def test_a_quote_never_heard_keeps_its_time_and_says_where_it_looked(tmp_path):
    rows = [card(1, 1000, Q1)]
    run(rows, FakeVod({"111": timeline({})}), tmp_path)
    assert rows[0]["at"] == 1000 and rows[0]["atCheck"] == "unconfirmed" and "deckAt" not in rows[0]
    assert rows[0]["notes"] == ["VOD time not confirmed: quote not heard in the stream audio 0:14:10-0:36:40"]


def test_a_new_offset_moves_nothing_until_the_larger_model_hears_it():
    deaf = lambda model, lo, hi, t: model == "sure" and 1180 <= t <= 1190  # noqa: E731
    rows = [card(1, 1000, Q1)]
    run(rows, FakeVod({"111": timeline({1180: Q1})}, deaf))
    assert rows[0]["at"] == 1000 and rows[0]["atCheck"] == "unconfirmed"
    assert rows[0]["notes"] == ["VOD time not confirmed: the quote may start at 0:19:40, not 0:16:40; "
                                "a second listen could not confirm it"]


def test_youtube_dead_and_short_cards_are_not_downloaded():
    rows = [{"n": 1, "id": "y", "vod": "https://www.youtube.com/watch?v=abcdefghijk", "at": 50,
             "text": f'"{Q1}"', "notes": []},
            card(2, 1000, Q1, alive=False),
            card(3, 1000, "Yeah, no.")]
    vod = FakeVod({"111": timeline({1000: Q1})})
    run(rows, vod)
    assert vod.fetches == []
    assert "atCheck" not in rows[0] and "atCheck" not in rows[1]
    assert rows[2]["atCheck"] == "unchecked" and rows[2]["at"] == 1000
    assert rows[2]["notes"] == ["VOD time not checked: the quote's opening is too short to find in the audio"]


# ---------------------------------------------------------------- never fatal, never slow

def test_the_desk_order_puts_the_main_list_before_one_streamers_overflow():
    """21 Dec: the first look reached a streamer's 11th-20th cards while main-list cards waited."""
    rows = [card(i + 1, 1000, Q1, vod=str(200 + i)) for i in range(12)]          # 12 Sliggy cards
    rows.append(card(13, 1000, Q2, vod="999", speaker="shanks_ttv"))
    rows.append(card(14, 1000, Q3, vod="998", speaker="tarik", voiceHold=True))
    rows.append(card(15, 1000, Q6, vod="997", speaker="zikzlol",
                     notes=["Top-up card kept from the 2026-12-20 deck: shown for one day."]))
    place = vodcheck.desk_order(rows)
    assert [r["n"] for r in sorted(rows, key=lambda r: place[id(r)])] == \
        [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 13, 11, 12, 15, 14]


def test_the_check_downloads_the_main_list_first(monkeypatch):
    monkeypatch.setattr(vodcheck, "FETCHERS", 1)   # one download at a time, in the order asked
    rows = [card(i + 1, 1000, Q1, vod=str(200 + i)) for i in range(12)]
    rows.append(card(13, 1000, Q2, vod="999", speaker="shanks_ttv"))
    speech = {str(200 + i): timeline({1000: Q1}, end=1100) for i in range(12)}
    speech["999"] = timeline({1000: Q2}, end=1100)
    vod = FakeVod(speech)
    run(rows, vod)
    first = list(dict.fromkeys(v for v, lo, hi in vod.fetches))
    assert first == [str(200 + i) for i in range(10)] + ["999", "210", "211"]
    assert all(r["atCheck"] == "ok" for r in rows)


def test_out_of_time_leaves_the_rest_with_the_decks_times():
    lock, now = threading.Lock(), [0.0]

    def clock():
        with lock:
            return now[0]

    vod = FakeVod({"111": timeline({1180 + 400 * i: q for i, q in enumerate([Q1, Q2, Q3, Q6])})})
    slow_fetch = vod.fetch

    def fetch(*a):
        with lock:
            now[0] += 30
        return slow_fetch(*a)

    rows = [card(i + 1, 1000 + 400 * i, q) for i, q in enumerate([Q1, Q2, Q3, Q6])]
    vodcheck.check(rows, fetch=fetch, hear=vod.hear, clock=clock, budget=100, log=lambda m: None)
    assert all(r["atCheck"] in ("unconfirmed", "unchecked") for r in rows)
    assert [r["at"] for r in rows] == [1000, 1400, 1800, 2200]
    assert all(any("ran out of time" in n for n in r["notes"]) for r in rows)


def test_a_rerun_the_same_day_downloads_nothing(tmp_path):
    rows = [card(1, 1000, Q1), card(2, 1400, Q2), card(3, 1800, Q3)]
    fresh = copy.deepcopy(rows)
    run(rows, FakeVod({"111": timeline({1000: Q1, 1580: Q2, 1980: Q3})}), tmp_path)
    assert [r["atCheck"] for r in rows] == ["ok", "moved", "moved"]

    class Offline(FakeVod):
        def fetch(self, *a):
            raise AssertionError("downloaded on a rerun")

    out = run(fresh, Offline({}), tmp_path)
    assert fresh == rows and out["cached"] == 3


def test_missing_tools_warn_once_and_change_nothing(monkeypatch):
    monkeypatch.setattr(vodcheck, "tool", lambda name: None)
    said = []
    rows = [card(1, 1000, Q1), card(2, 1400, Q2)]
    before = copy.deepcopy(rows)
    vodcheck.check(rows, log=said.append)
    assert rows == before
    warnings = [s for s in said if s.startswith("WARNING")]
    assert len(warnings) == 1 and "yt-dlp" in warnings[0] and "whisper-cli" in warnings[0]


def test_failed_downloads_never_raise():
    def fetch(*a):
        raise RuntimeError("HTTP Error 403: Forbidden")

    said = []
    rows = [card(1, 1000, Q1), card(2, 1400, Q2)]
    vodcheck.check(rows, fetch=fetch, hear=lambda *a: [], log=said.append)
    assert [r["at"] for r in rows] == [1000, 1400]
    assert all(r["atCheck"] == "unchecked" for r in rows)
    assert rows[0]["notes"] == ["VOD time not checked: the stream audio could not be downloaded or transcribed"]
    assert any("stopped early" in s for s in said)


def test_checking_a_moved_card_again_keeps_one_note():
    rows = [card(1, 1000, Q1)]
    vod = FakeVod({"111": timeline({1180: Q1})})
    run(rows, vod)
    first = copy.deepcopy(rows)
    run(rows, vod)
    assert rows == first
    assert rows[0]["deckAt"] == 1000 and len(rows[0]["notes"]) == 1



def test_a_window_that_comes_back_short_is_not_trusted(tmp_path, monkeypatch):
    """A segment lost on the way shortens the audio and makes every later word early: the
    cloud job's fault on 18 Dec. The end of the VOD is not a loss."""
    audio = vodcheck.Audio(tmp_path, "yt-dlp", "ffmpeg", "whisper-cli")
    ran = []

    def fake_run(cmd, timeout):
        ran.append(cmd)
        Path(cmd[-1]).write_bytes(b"\0" * (44 + 32000 * 50))   # 50 s of audio

    monkeypatch.setattr(vodcheck, "run", fake_run)
    monkeypatch.setattr(audio, "playlist", lambda vod, timeout=60: ("https://cdn.example/a/index-dvr.m3u8", 30000.0))
    with pytest.raises(vodcheck.Skip, match="10s short"):
        audio.fetch("111", 1000, 1060, 30)
    assert ran[0][ran[0].index("-ss") + 1:ran[0].index("-ss") + 4] == ["1000", "-t", "60"]
    assert "-seg_max_retry" in ran[0]
    monkeypatch.setattr(audio, "playlist", lambda vod, timeout=60: ("https://cdn.example/a/index-dvr.m3u8", 1050.0))
    assert audio.fetch("111", 1000, 1060, 30).exists()
