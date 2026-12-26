"""board/refresh.py and board/apply_names.py: the desk's build, and the cards it keeps for later mornings."""
import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("refresh", Path(__file__).with_name("refresh.py"))
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)

YT = "https://www.youtube.com/watch?v="
NOV = lambda d: dt.date(2026, 11, d)  # noqa: E731


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(refresh, "HOME", tmp_path)
    monkeypatch.setattr(refresh, "PUB", tmp_path / "pub")
    monkeypatch.setattr(refresh, "IMG", tmp_path / "pub" / "img")
    monkeypatch.setattr(refresh, "CARRY", tmp_path / "carry")
    monkeypatch.setattr(refresh, "KEEP_DAYS", 3)
    monkeypatch.setattr(refresh, "live_twitch", lambda vods: set())
    monkeypatch.setattr(refresh, "check_vod_times", lambda rows: None)
    (tmp_path / "pub" / "img").mkdir(parents=True)
    return tmp_path


def row(board, n, vid, uploaded="", photos=2, fit=0, notes=None):
    """A desk row as valorant() writes it, with its photos on disk."""
    images = []
    for i in range(photos):
        name = f"c{n:03d}-{i}.jpg"
        (board / "pub" / "img" / name).write_bytes(b"jpg" * 10)
        images.append({"path": f"img/{name}", "bytes": 30})
    return {"n": n, "id": f"id-{vid}", "speaker": "FNS", "text": f"quote {vid}", "vod": YT + vid,
            "notes": list(notes or []), "fit": fit, "date": uploaded, "uploaded": uploaded,
            "thumbs": [], "images": images}


def clear_img(board):
    for p in (board / "pub" / "img").iterdir():
        p.unlink()


# ---------------------------------------------------------- dating a card

def test_a_card_without_a_closing_date_line_is_dated_by_its_upload(board):
    cards = [
        {"n": 1, "text": '"words"\n\n[Shanks Stream, Nov 13]', "vod": "https://www.twitch.tv/videos/1"},
        {"n": 2, "text": '"words"', "vod": YT + "a" * 11, "uploaded": "2026-11-13"},
        {"n": 3, "text": '"words"', "vod": YT + "b" * 11, "vodAgeDays": 1.1},
        {"n": 4, "text": '"words"', "vod": YT + "c" * 11, "vodAgeDays": None},
    ]
    built = dt.datetime(2026, 11, 14, 5, 30, tzinfo=dt.timezone.utc)
    rows = refresh.valorant(cards, NOV(14), built)
    assert [r["date"] for r in rows] == ["2026-11-13", "2026-11-13", "2026-11-13", ""]
    assert [r["uploaded"] for r in rows] == ["", "2026-11-13", "2026-11-13", ""]


def test_the_closing_date_line_still_wins(board):
    cards = [{"n": 1, "text": '"words"\n\n[FNS Stream, Nov 12]', "vod": YT + "a" * 11,
              "uploaded": "2026-11-13"}]
    assert refresh.valorant(cards, NOV(14))[0]["date"] == "2026-11-12"


# ---------------------------------------------------------- the window

def test_a_youtube_card_stays_up_for_keep_days_from_its_deck(board):
    # Uploaded Nov 12, first on the Nov 13 deck: shown Nov 13, 14 and 15 (KEEP_DAYS is 3 here), gone Nov 16.
    first = refresh.with_carry([row(board, 1, "v1", "2026-11-12")], NOV(13))
    assert len(first) == 1
    assert (board / "carry" / "id-v1.json").is_file()
    assert sorted(p.name for p in (board / "carry" / "img").iterdir()) == ["id-v1-0.jpg", "id-v1-1.jpg"]

    clear_img(board)
    second = refresh.with_carry([row(board, 1, "other", "2026-11-14")], NOV(14))
    carried = [r for r in second if r["id"] == "id-v1"]
    assert len(carried) == 1
    assert carried[0]["n"] == 2
    assert [im["path"] for im in carried[0]["images"]] == ["img/yt-id-v1-0.jpg", "img/yt-id-v1-1.jpg"]
    assert all((board / "pub" / im["path"]).is_file() for im in carried[0]["images"])

    clear_img(board)
    assert [r["id"] for r in refresh.with_carry([], NOV(15))] == ["id-other", "id-v1"]   # newest deck first
    clear_img(board)
    assert [r["id"] for r in refresh.with_carry([], NOV(16))] == ["id-other"]
    assert not (board / "carry" / "id-v1.json").exists()
    assert not list((board / "carry" / "img").glob("id-v1-*"))


def test_an_undated_youtube_card_is_never_kept(board, capsys):
    """Until 14 Nov every YouTube card was undated: written to carry/ and deleted in one pass."""
    rows = refresh.with_carry([row(board, 1, "v1", "")], NOV(14))
    assert len(rows) == 1                      # today's page still shows it
    assert not list((board / "carry").glob("*.json"))
    assert not list((board / "carry" / "img").iterdir())
    assert "1 YouTube card(s) have no upload date" in capsys.readouterr().out


def test_an_undated_card_left_in_carry_is_cleared(board):
    (board / "carry" / "img").mkdir(parents=True)
    (board / "carry" / "img" / "id-old-0.jpg").write_bytes(b"x")
    (board / "carry" / "id-old.json").write_text(json.dumps(
        {"id": "id-old", "text": "t", "date": "", "images": [{"path": "id-old-0.jpg"}]}))
    assert refresh.with_carry([], NOV(14)) == []
    assert not (board / "carry" / "id-old.json").exists()
    assert not (board / "carry" / "img" / "id-old-0.jpg").exists()


def test_the_kept_note_is_never_stacked(board):
    old = "YouTube card kept from the 2026-11-12 deck: YouTube cards stay up for 3 days from upload."
    refresh.with_carry([row(board, 1, "v1", "2026-11-13", notes=["real note", old, old])], NOV(13))
    kept = json.loads((board / "carry" / "id-v1.json").read_text())
    assert kept["notes"] == ["real note"]
    clear_img(board)
    carried = refresh.with_carry([], NOV(14))[0]
    assert carried["notes"][0] == "real note"
    assert len([n for n in carried["notes"] if n.startswith("YouTube card kept from")]) == 1
    assert "uploaded 2026-11-13" in carried["notes"][-1]


def test_a_card_outside_the_window_is_not_written(board):
    refresh.with_carry([row(board, 1, "v1", "2026-11-10")], NOV(14))
    assert not list((board / "carry").glob("*.json"))


# ---------------------------------------------------------- the Artifact caps

def test_carried_cards_that_do_not_fit_are_left_off_not_fatal(board, monkeypatch, capsys):
    refresh.with_carry([row(board, 1, "a", "2026-11-12")], NOV(12))
    clear_img(board)
    second = row(board, 2, "b", "2026-11-13")
    second["standalone"] = "stands_alone"
    refresh.with_carry([row(board, 1, "c", "2026-11-13"), second], NOV(13))
    clear_img(board)
    # Room for today's 2 photos + 4 carried photos (30 bytes each) beside the page.
    monkeypatch.setattr(refresh, "MAX_VERSION_BYTES", refresh.MAX_PAGE_BYTES + 180)
    rows = refresh.with_carry([row(board, 1, "today", "2026-11-14")], NOV(14))
    # Newest deck first, each deck's best first: b stands alone, then c; a is left off.
    assert [r["id"] for r in rows] == ["id-today", "id-b", "id-c"]
    assert sum(im["bytes"] for r in rows for im in r["images"]) <= 180
    assert (board / "carry" / "id-a.json").is_file()   # still in window: tried again tomorrow
    assert "left 1 carried card(s) off" in capsys.readouterr().out


def test_carried_cards_respect_the_page_size_cap(board, monkeypatch):
    refresh.with_carry([row(board, 1, "a", "2026-11-13")], NOV(13))
    clear_img(board)
    today = [row(board, 1, "today", "2026-11-14")]
    monkeypatch.setattr(refresh, "MAX_PAGE_BYTES", refresh.PAGE_MARGIN + len(json.dumps(today)) + 50)
    assert [r["id"] for r in refresh.with_carry(today, NOV(14))] == ["id-today"]


def write_plan_inputs(board, photos, published):
    for i in range(photos):
        (board / "pub" / "img" / f"c{i:03d}-0.jpg").write_bytes(b"x")
    (board / "pub" / "quote-desk.html").write_text("<html></html>")
    (board / "published-manifest.json").write_text(json.dumps(published))


def test_plan_counts_todays_photos_not_yesterdays_removals(board):
    # 400 photos today, 300 of yesterday's to remove: 701 files under the old count, 401 now.
    write_plan_inputs(board, 400, [f"img/yt-old{i}-0.jpg" for i in range(300)])
    refresh.plan()
    plan = json.loads((board / "publish-plan.json").read_text())
    assert sum(len(b) for b in plan["batches"]) == 400 and len(plan["remove"]) == 300


def test_plan_still_refuses_a_version_over_the_file_cap(board):
    write_plan_inputs(board, refresh.MAX_VERSION_FILES, [])
    with pytest.raises(SystemExit) as stop:
        refresh.plan()
    assert stop.value.code == 3


def test_plan_refuses_a_version_over_256mb(board, monkeypatch):
    write_plan_inputs(board, 3, [])
    monkeypatch.setattr(refresh, "MAX_VERSION_BYTES", 10)
    with pytest.raises(SystemExit) as stop:
        refresh.plan()
    assert stop.value.code == 3


# ---------------------------------------------------------- 22 Nov: a 288-card deck

def test_photos_go_into_packs_and_come_out_byte_for_byte(board, monkeypatch):
    monkeypatch.setattr(refresh, "PACK_BYTES", 100)
    rows, originals = [], {}
    for n in range(1, 6):
        images = []
        for i in range(2):
            name = f"c{n:03d}-{i}.jpg"
            data = bytes([n, i]) * (20 + n)
            (board / "pub" / "img" / name).write_bytes(data)
            originals[(n, i)] = data
            images.append({"path": f"img/{name}", "bytes": len(data)})
        rows.append({"n": n, "images": images})
    packs = refresh.pack_photos(rows, NOV(22))
    files = sorted(p.name for p in (board / "pub" / "img").iterdir())
    assert packs > 1 and all(refresh.PACK.match(f) for f in files) and files[0] == "p1122-00.jpg"
    for r in rows:
        for i, im in enumerate(r["images"]):
            blob = (board / "pub" / im["path"]).read_bytes()
            assert im["pack"] == len(blob)
            assert blob[im["offset"]:im["offset"] + im["bytes"]] == originals[(r["n"], i)]
    refresh.plan()   # packs are what the publish sends
    sent = [p for b in json.loads((board / "publish-plan.json").read_text())["batches"] for p in b]
    assert sorted(sent) == [f"img/{f}" for f in files]


def test_a_rerun_replaces_yesterdays_packs(board):
    (board / "pub" / "img" / "p1121-00.jpg").write_bytes(b"old")
    (board / "pub" / "img" / "c001-0.jpg").write_bytes(b"new photo")
    rows = [{"n": 1, "images": [{"path": "img/c001-0.jpg", "bytes": 9}]}]
    refresh.pack_photos(rows, NOV(22))
    assert sorted(p.name for p in (board / "pub" / "img").iterdir()) == ["p1122-00.jpg"]


def _thumb(w=300, h=420, seed=0):
    import base64
    import io
    import random
    from PIL import Image
    rnd = random.Random(seed)
    img = Image.new("RGB", (w, h))
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(w * h)])
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def test_thumbnails_shrink_only_when_the_page_would_not_fit():
    rows = [{"n": n, "thumbs": [_thumb(seed=n), _thumb(seed=n + 50)]} for n in range(4)]
    total = refresh._thumb_bytes(rows)
    assert refresh.shrink_thumbs(rows, total + 1) == 0          # a normal day: untouched
    assert refresh._thumb_bytes(rows) == total
    assert refresh.shrink_thumbs(rows, total // 2) > 0
    assert refresh._thumb_bytes(rows) <= total // 2
    import base64
    for r in rows:
        for t in r["thumbs"]:
            assert t.startswith("data:image/jpeg;base64,") and base64.b64decode(t.split(",", 1)[1])[:2] == b"\xff\xd8"


# ---------------------------------------------------------- apply_names

def test_a_name_repair_does_not_write_the_kept_note_back_to_carry(tmp_path):
    kept_note = "YouTube card kept from the 2026-11-13 deck (uploaded 2026-11-13): YouTube cards stay up for 3 days from upload."
    card = {"n": 5, "id": "abc", "text": "Terka said it", "notes": ["'Terka' is not in roster.json", kept_note]}
    (tmp_path / "desk-data.json").write_text(json.dumps([card]))
    (tmp_path / "carry").mkdir()
    (tmp_path / "carry" / "abc.json").write_text(json.dumps(
        {**card, "notes": ["'Terka' is not in roster.json"], "date": "2026-11-13"}))
    repairs = tmp_path / "repairs.json"
    repairs.write_text(json.dumps([{"n": 5, "was": "Terka", "now": "Derke", "flag": ""}]))
    subprocess.run([sys.executable, str(Path(__file__).with_name("apply_names.py")), str(repairs)],
                   check=True, capture_output=True, env={**os.environ, "QUOTE_BOARD_HOME": str(tmp_path)})
    kept = json.loads((tmp_path / "carry" / "abc.json").read_text())
    assert kept["text"] == "Derke said it"
    assert kept["date"] == "2026-11-13"
    assert not any(n.startswith("YouTube card kept from") for n in kept["notes"])
    assert "name repaired: Terka → Derke, confirmed on Liquipedia" in kept["notes"]
    # The page's copy keeps today's note: only the carried copy drops it.
    page = json.loads((tmp_path / "desk-data.json").read_text())[0]
    assert kept_note in page["notes"]


# ---------------------------------------------------------- removed speakers

def test_coach_mini_is_left_off_the_desk(board):
    # George, 14 Nov: "remove mini from the quote desk".
    cards = [
        {"n": 1, "speaker": "coachmini", "text": '🎙️ Coach Mini 🇬🇧 on Astra:\n\n"words"', "vod": "https://www.twitch.tv/videos/1"},
        {"n": 2, "speaker": "", "text": '🎙️ Coach Mini 🇬🇧 on roster moves:\n\n"words"', "vod": YT + "a" * 11},
        {"n": 3, "speaker": "gofns", "text": '🎙️ FNS 🇨🇦 on Mini joining a team:\n\n"words"', "vod": YT + "b" * 11},
        {"n": 4, "speaker": "tenz", "text": '🎙️ TenZ 🇨🇦 on the minimap:\n\n"words"', "vod": YT + "c" * 11},
    ]
    assert [r["n"] for r in refresh.valorant(cards, NOV(14))] == [3, 4]


def test_todays_cards_that_would_overflow_a_version_are_left_off_from_the_end(board, monkeypatch, capsys):
    # 25 Nov 2026: a bigger deck must publish its best cards, never refuse the whole morning.
    monkeypatch.setattr(refresh, "MAX_VERSION_BYTES", refresh.MAX_PAGE_BYTES + 1000)
    monkeypatch.setattr(refresh, "TODAY_PHOTO_SHARE", 1.0)
    (refresh.PUB / "img").mkdir(parents=True, exist_ok=True)
    rows = []
    for i in range(5):
        p = refresh.PUB / "img" / f"c{i}.jpg"
        p.write_bytes(b"x" * 300)
        rows.append({"id": f"c{i}", "images": [{"path": f"img/c{i}.jpg", "bytes": 300}]})
    kept = refresh.fit_today(rows)
    assert [r["id"] for r in kept] == ["c0", "c1", "c2"]
    assert "left 2 of 5 cards off" in capsys.readouterr().out
    assert not (refresh.PUB / "img" / "c4.jpg").exists() and (refresh.PUB / "img" / "c0.jpg").exists()
    assert refresh.fit_today(rows[:2]) == rows[:2]


def test_the_next_box_stops_where_the_next_card_starts():
    """George, 28 November 2026: "a lot of random duplicates".

    Sliggy's 2:02:46 card's box carried the 2:03:42 card's opening, so he read
    the same words twice. The box now stops where the next card starts.
    """
    said = ("Is this a tier 1 matchup? Not at the moment. The double pistol. "
            "Which two teams are looking most likely to go to kick off? Who did I say? "
            "I said I think I settled on Na Vi and then I don't know who else goes with them.")
    words = [{"text": t, "start": 100 + i, "end": 100.5 + i} for i, t in enumerate(said.split())]
    card = '🎙️ Sliggy on the level: "Is this a tier 1 matchup? Not at the moment. The double pistol."'
    full = refresh.next_words(words, card, 100)
    assert full.startswith("Which two teams")
    nxt = 100 + said.split().index("Which")
    assert refresh.next_words(words, card, 100, stop_at=nxt) == ""
    later = 100 + said.split().index("Who")
    assert refresh.next_words(words, card, 100, stop_at=later).startswith("Which two teams")
    assert "Who did I say" not in refresh.next_words(words, card, 100, stop_at=later)


# ---------------------------------------------------------- the rotation

def test_the_standalone_verdict_reaches_the_desk(board):
    """8 Dec 2026: the desk's deck order takes turns by streamer and keeps the
    worker's voice doubts below every postable card, so the verdict must survive
    into desk-data. A deck built before the field existed reads as no verdict."""
    cards = [{"n": 1, "text": '"words"', "vod": YT + "a" * 11, "standalone": "voice_doubt"},
             {"n": 2, "text": '"words"', "vod": YT + "b" * 11}]
    assert [r["standalone"] for r in refresh.valorant(cards, NOV(14))] == ["voice_doubt", ""]


# ---------------------------------------------------------- English only (George, 18 Dec 2026)

LUKXO = ('🎙️ lukxo 🇧🇷 on why NA orgs rate canezerra 🇺🇸:\n\n"Qual o sentido do canizeira 🇺🇸 ser player querido '
         'por todas as orgs do NA?\n\nPorque eu fiquei sabendo que a G2 🇺🇸 tava ali por volta, a Sentinels 🇺🇸, '
         'e a NRG 🇺🇸 tava, não, o ponto meu não é nem esse cancelamento dele, eu não sei o que aconteceu ou nada, '
         'mas tipo assim, meu ponto não é esse."\n\n[lukxo Stream, Dec 17]')
SLIGGY = ('🎙️ Sliggy 🇬🇧 on Team LIQUID\'s ceiling:\n\n"What do you think of the Team Liquid 🇳🇱 roster?\n\n'
          'It\'s good, man.\n\nIt can get, like, top four out of Masters."\n\n[Sliggy Stream, Dec 17]')


def test_a_portuguese_card_is_left_off_and_an_english_one_kept(board, capsys):
    assert refresh.not_english({"text": LUKXO})
    assert not refresh.not_english({"text": SLIGGY})
    # an English quote that names a Brazilian team or player is still English
    assert not refresh.not_english({"text": '🎙️ Tarik 🇺🇸 on LOUD:\n\n"LOUD with aspas and Less, man, that '
                                            'team was unreal."\n\n[Tarik Stream, Dec 17]'})
    cards = [{"n": 3, "speaker": "lukxo", "text": LUKXO}, {"n": 1, "speaker": "sliggytv", "text": SLIGGY}]
    kept = [c for c in cards if not refresh.not_english(c)]
    assert [c["n"] for c in kept] == [1]


# ---------------------------------------------------------- VOD times (George, 18 Dec 2026)

def test_valorant_checks_the_vod_times_of_its_rows(board, monkeypatch):
    seen = []
    monkeypatch.setattr(refresh, "check_vod_times", lambda rows: seen.append([r["n"] for r in rows]))
    refresh.valorant([{"n": 1, "text": '"words"', "vod": YT + "a" * 11}], NOV(14))
    assert seen == [[1]]


def test_a_vod_check_that_breaks_never_stops_the_build(monkeypatch, capsys):
    def boom(rows, **kw):
        raise RuntimeError("whisper fell over")

    monkeypatch.setattr(refresh.vodcheck, "check", boom)
    refresh.check_vod_times([{"n": 1}])
    assert "VOD time check failed (RuntimeError: whisper fell over)" in capsys.readouterr().out


def test_the_vod_check_fits_inside_the_morning_limit(monkeypatch):
    """morning.py stops refresh.py after 540s; the check leaves the steps after it 180s."""
    got = {}
    monkeypatch.setattr(refresh.vodcheck, "check", lambda rows, cache, budget: got.update(budget=budget))
    monkeypatch.setenv("QUOTE_BOARD_REFRESH_DEADLINE", str(time.time() + 400))
    refresh.check_vod_times([])
    assert 210 <= got["budget"] <= 220
    monkeypatch.delenv("QUOTE_BOARD_REFRESH_DEADLINE")
    refresh.check_vod_times([])
    assert got["budget"] == refresh.vodcheck.BUDGET


def test_the_next_box_reads_the_cloud_transcript_at_the_decks_time(board, monkeypatch):
    """A card the check moved keeps the deck's time in deckAt, and the cloud transcript is timed
    like the deck, so the box is found there and not at the corrected time."""
    said = ("Is this a tier 1 matchup? Not at the moment. The double pistol. "
            "Which two teams are looking most likely to go to kick off?")
    words = [{"text": t, "start": 100 + i, "end": 100.5 + i} for i, t in enumerate(said.split())]
    (board / "transcripts").mkdir()
    (board / "transcripts" / "n-sliggytv-123.json").write_text(json.dumps({"words": words}))
    monkeypatch.setattr(refresh, "TRANSCRIPTS", board / "transcripts")
    monkeypatch.setattr(refresh, "_transcript_paths", lambda: {"123": "gs://decks/n-sliggytv-123.json"})
    row = {"n": 1, "vod": "https://www.twitch.tv/videos/123", "at": 278, "deckAt": 100,
           "text": '🎙️ Sliggy on the level: "Is this a tier 1 matchup? Not at the moment. The double pistol."'}
    assert refresh.follow_ups([row]) == 1
    assert row["after"].startswith("Which two teams")


def test_the_next_box_gets_the_same_name_repairs_as_the_quote(board, monkeypatch):
    """"Add to quote" pastes the box into the post, and it comes straight from the transcript."""
    said = ("They will not be a champ winning team this year. "
            "but i think L0ud fans should be happy and i'm sure Teho gets nerfed soon anyway.")
    words = [{"text": t, "start": 100 + i, "end": 100.5 + i} for i, t in enumerate(said.split())]
    (board / "transcripts").mkdir()
    (board / "transcripts" / "n-timotino07-123.json").write_text(json.dumps({"words": words}))
    monkeypatch.setattr(refresh, "TRANSCRIPTS", board / "transcripts")
    monkeypatch.setattr(refresh, "_transcript_paths", lambda: {"123": "gs://decks/n-timotino07-123.json"})
    row = {"n": 1, "vod": "https://www.twitch.tv/videos/123", "at": 100,
           "text": '🎙️ Timotino on LOUD:\n\n"They will not be a champ winning team this year."'}
    assert refresh.follow_ups([row]) == 1
    assert row["after"] == "but I think LOUD fans should be happy and I'm sure Tejo gets nerfed soon anyway."
    monkeypatch.setattr(refresh, "editorial", None)     # a base image without the worker: the words as said
    assert refresh.names_right("i think L0ud") == "i think L0ud"


# ---------------------------------------------------------- used marks and top-ups (20 Dec 2026)

TW = "https://www.twitch.tv/videos/"


def test_a_cards_key_is_its_video_and_its_quoted_words():
    a = {"text": '\U0001f399\ufe0f Sliggy on X:\n\n\u201cIt\u2019s  the BEST, honestly.\u201d\n\n[Sliggy Stream, Dec 19]',
         "vod": TW + "2963336526?t=10s"}
    b = {"text": '\U0001f399\ufe0f Sliggy \U0001f1ec\U0001f1e7 on another header:\n\n"it\'s the best honestly"', "vod": TW + "2963336526"}
    assert refresh.quote_words(a["text"]) == ["it's", "the", "best", "honestly"]
    assert refresh.card_key(a) == refresh.card_key(b)
    assert refresh.card_key(a).startswith("2963336526-")
    assert refresh.source_id(YT + "6Z851JRZopM&t=5s") == "yt-6Z851JRZopM"
    assert refresh.card_key({"text": "x", "vod": TW + "1"}) != refresh.card_key({"text": "x", "vod": TW + "2"})


def test_a_recut_of_the_same_passage_is_the_same_passage():
    said = "so the thing about this team is they never had a real igl and it showed".split()
    assert refresh.same_passage(said[2:], said)
    assert not refresh.same_passage("a completely different sentence about maps and agents".split(), said)


def _deck_card(n, cid, text, vod, photos=1):
    import base64
    jpg = "data:image/jpeg;base64," + base64.b64encode(f"photo-{cid}".encode()).decode()
    return {"n": n, "id": cid, "speaker": "sliggytv", "text": text, "vod": vod, "files": [jpg] * photos}


def test_a_topup_adds_only_new_cards_and_sends_only_their_photos(board, monkeypatch):
    monkeypatch.setattr(refresh, "follow_ups", lambda rows: 0)
    day = dt.date(2026, 12, 20)
    img = board / "pub" / "img"
    (img / "p1220-00.jpg").write_bytes(b"x" * 60)
    (board / "published-manifest.json").write_text(json.dumps(["img/p1220-00.jpg"]))
    old = [{"n": 1, "id": "a", "speaker": "sliggytv", "text": '"one two three four five six"', "vod": TW + "111",
            "notes": [], "thumbs": [], "images": [{"path": "img/p1220-00.jpg", "offset": 0, "bytes": 30, "pack": 60}]},
           {"n": 2, "id": "b", "speaker": "sliggytv", "text": '"seven eight nine ten eleven twelve"', "vod": TW + "111",
            "notes": [], "thumbs": [], "images": [{"path": "img/p1220-00.jpg", "offset": 30, "bytes": 30, "pack": 60}]}]
    (board / "published-desk.json").write_text(json.dumps(old))
    (img / "c009-0.jpg").write_bytes(b"left by a top-up that was never stamped")
    cards = [_deck_card(1, "a2", '"one two three four five six seven"', TW + "111"),       # a re-cut of a
             _deck_card(2, "new", '"totally different words are spoken here now"', TW + "222", photos=2),
             _deck_card(3, "b2", '"seven eight nine ten eleven twelve"', TW + "111")]      # b, re-timed
    rows, new = refresh.topup(cards, day, None, "07:48")
    assert [r["id"] for r in rows] == ["a", "b", "new"]
    assert [r["id"] for r in new] == ["new"]
    assert new[0]["n"] == 3 and new[0]["added"] == "07:48"
    assert 1 < new[0]["pos"] < 2               # just after card a, which the rebuilt deck ranks above it
    assert rows[0]["images"] == old[0]["images"] and rows[0]["key"] and rows[0]["pos"] == 1
    assert sorted(p.name for p in img.iterdir()) == ["p1220-00.jpg", "p1220-01.jpg"]
    assert (img / "p1220-00.jpg").read_bytes() == b"x" * 60
    assert [im["path"] for im in new[0]["images"]] == ["img/p1220-01.jpg"] * 2
    refresh.plan(topup_only=True)
    plan = json.loads((board / "publish-plan.json").read_text())
    assert plan == {"batches": [["img/p1220-01.jpg"]], "remove": []}
    assert json.loads((board / "manifest.json").read_text()) == ["img/p1220-00.jpg", "img/p1220-01.jpg"]


def test_a_topup_before_published_desk_exists_starts_from_the_mornings_rows(board, monkeypatch):
    monkeypatch.setattr(refresh, "follow_ups", lambda rows: 0)
    morning_rows = [{"n": 1, "id": "a", "speaker": "x", "text": '"one two three four"', "vod": TW + "111",
                     "notes": ["YouTube card kept from the 2026-12-19 deck (uploaded 2026-12-19): ..."],
                     "thumbs": [], "images": []}]
    (board / "desk-data.json").write_text(json.dumps(morning_rows))
    rows = refresh.published_rows()
    assert rows[0]["carried"] is True and rows[0]["pos"] == 1 and rows[0]["src"] == "111"


def test_a_carried_card_that_recuts_todays_passage_is_not_carried(board):
    first = row(board, 1, "v1aaaaaaaaa", "2026-11-12")
    first["text"] = '"we were never going to win that map and everybody knew it"'
    refresh.with_carry([first], NOV(13))
    clear_img(board)
    today = row(board, 1, "v1aaaaaaaaa", "2026-11-12")
    today["id"] = "id-other"
    today["text"] = '"we were never going to win that map and everybody knew it honestly"'
    for r in (first, today):
        refresh.ensure_key(r)
    rows = refresh.with_carry([today], NOV(14))
    assert [r["id"] for r in rows] == ["id-other"]


def test_valorant_rows_carry_key_src_and_pos(board):
    rows = refresh.valorant([{"n": 7, "text": '"words here"', "vod": TW + "42"}], NOV(14))
    assert rows[0]["src"] == "42" and rows[0]["pos"] == 7 and rows[0]["key"].startswith("42-")


PT = '"Eu acho que a gente não vai jogar isso aqui agora, mano, porque você sabe que tá muito difícil"'


def test_a_carried_card_not_in_english_is_left_off(board, capsys):
    # 20 Dec 2026: lukxo's Portuguese card (uploaded 17 Dec) was kept in carry/ before the
    # language check and came back onto the desk as a carried card.
    pt = row(board, 1, "ptaaaaaaaaa", "2026-11-12")
    pt["speaker"], pt["text"] = "lukxo", PT
    en = row(board, 2, "enaaaaaaaaa", "2026-11-12")
    en["text"] = '"we were never going to win that map and everybody knew it"'
    refresh.with_carry([pt, en], NOV(13))
    clear_img(board)
    rows = refresh.with_carry([], NOV(14))
    assert [r["id"] for r in rows] == ["id-enaaaaaaaaa"]
    assert "left off 1 carried card(s) not in English: lukxo" in capsys.readouterr().out


def test_a_topup_takes_a_card_not_in_english_off_the_page(board, monkeypatch, capsys):
    monkeypatch.setattr(refresh, "follow_ups", lambda rows: 0)
    page = [{"n": 1, "id": "a", "speaker": "x", "text": '"one two three four five six"', "vod": TW + "111",
             "notes": [], "thumbs": [], "images": []},
            {"n": 2, "id": "pt", "speaker": "lukxo", "text": PT, "vod": YT + "ptaaaaaaaaa",
             "notes": ["YouTube card kept from the 2026-12-19 deck (uploaded 2026-12-17): ..."],
             "thumbs": [], "images": []}]
    (board / "published-desk.json").write_text(json.dumps(page))
    cards = [_deck_card(1, "a", '"one two three four five six"', TW + "111", photos=0),
             _deck_card(2, "new", '"totally different words are spoken here now"', TW + "222", photos=0)]
    rows, new = refresh.topup(cards, dt.date(2026, 12, 20), None, "07:48")
    assert [r["id"] for r in rows] == ["a", "new"]
    assert new[0]["n"] == 3                 # after the card that left: numbers are never reused
    assert "took 1 card(s) not in English off the page: #2 lukxo" in capsys.readouterr().out


# ---------------------------------------------------------- X posts (21 Dec 2026)

X = "https://x.com/Sentinels/status/"


def test_an_x_card_is_carried_like_a_youtube_card(board):
    """The X feed's cards come through the same clip path and are posted as rarely, so they stay up
    for the same days from the post (worker/x_inbox.py)."""
    card = row(board, 1, "v1", "2026-11-12")
    card["vod"] = X + "2133696984221643218"
    assert refresh.is_x_post(card) and not refresh.is_youtube(card)
    assert refresh.source_id(card["vod"]) == "x-2133696984221643218"
    assert len(refresh.with_carry([card], NOV(13))) == 1
    assert (board / "carry" / "id-v1.json").is_file()

    clear_img(board)
    second = refresh.with_carry([row(board, 1, "other", "2026-11-14")], NOV(14))
    carried, = [r for r in second if r["id"] == "id-v1"]
    assert carried["vod"] == X + "2133696984221643218"
    assert carried["notes"][-1].startswith("YouTube card kept from the 2026-11-13 deck (uploaded 2026-11-12)")


def test_a_twitch_or_other_link_is_not_an_x_post():
    assert not refresh.is_x_post({"vod": "https://www.twitch.tv/videos/1"})
    assert not refresh.is_x_post({"vod": "https://x.com/home"})
    assert refresh.source_id("https://www.twitch.tv/videos/123") == "123"


# ---------------------------------------------------------- a top-up's cards (21 Dec 2026)

DEC = lambda d: dt.date(2026, 12, d)  # noqa: E731


def _evening_topup(board, monkeypatch, extra):
    """The 20 Dec page (one Twitch card), then an evening top-up that adds `extra`."""
    monkeypatch.setattr(refresh, "follow_ups", lambda rows: 0)
    page = [{"n": 1, "id": "a", "speaker": "sliggytv", "text": '"one two three four five six"', "vod": TW + "111",
             "notes": [], "thumbs": [], "images": []}]
    (board / "published-desk.json").write_text(json.dumps(page))
    cards = [_deck_card(1, "a", '"one two three four five six"', TW + "111", photos=0)] + extra
    return refresh.topup(cards, DEC(20), None, "07:48")


def test_a_topup_card_comes_back_on_later_mornings(board, monkeypatch, capsys):
    rows, new = _evening_topup(board, monkeypatch, [
        _deck_card(2, "late", '"we were never going to win that map and everybody knew it"', TW + "222")])
    assert [r["id"] for r in new] == ["late"]
    kept = json.loads((board / "carry" / "late.json").read_text())
    assert kept["topupDay"] == "2026-12-20" and kept["topupSince"] == "07:48" and "added" not in kept
    assert not (board / "carry" / "a.json").exists()   # the morning build keeps its own cards, not the top-up
    # 21 Dec, 07:05: the morning build starts from a clean photo folder and a deck without the card.
    clear_img(board)
    today = [row(board, 1, "mornaaaaaaa", "2026-12-21")]
    today[0]["text"] = '"a completely different sentence about maps and agents and the meta"'
    morning = refresh.with_carry(today, DEC(21))
    assert [r["id"] for r in morning] == ["id-mornaaaaaaa", "late"]
    late = morning[1]
    assert late["carried"] == "2026-12-20" and late["key"] == new[0]["key"]
    assert late["notes"][-1].startswith("Top-up card kept from the 2026-12-20 top-up (new since 07:48 that day)")
    assert [im["path"] for im in late["images"]] == ["img/yt-late-0.jpg"]
    assert (board / "pub" / "img" / "yt-late-0.jpg").is_file()
    assert "1 from last evening's top-up" in capsys.readouterr().out
    # 22 Dec: still there, after the 21 Dec deck's card (KEEP_DAYS is 3 here). 23 Dec: gone, photos and all.
    clear_img(board)
    assert [r["id"] for r in refresh.with_carry([], DEC(22))] == ["id-mornaaaaaaa", "late"]
    clear_img(board)
    assert [r["id"] for r in refresh.with_carry([], DEC(23))] == ["id-mornaaaaaaa"]
    assert not (board / "carry" / "late.json").exists()
    assert not (board / "carry" / "img" / "late-0.jpg").exists()


# ---------------------------------------------------------- every deck's unused cards, for a week (26 Dec 2026)
#
# George, 26 Dec 2026: "what happened to the rest of the quotes being added like they usually are as an
# option? ... why are there only 8 quotes?"

def twitch(board, n, vid, speaker="tarik", standalone="stands_alone", **extra):
    r = row(board, n, vid)
    r.update({"vod": TW + str(1000 + n), "text": f'🎙️ X on {vid}:\n\n"{vid} says something nobody else said {n}"',
              "speaker": speaker, "standalone": standalone, "date": "2026-12-20", "pos": n, **extra})
    return r


def carry_ids(board):
    return sorted(p.stem for p in (board / "carry").glob("*.json"))


def test_a_decks_own_twitch_cards_stay_as_an_option(board, capsys):
    refresh.with_carry([twitch(board, 1, "x")], DEC(20))
    assert carry_ids(board) == ["id-x"]
    for day in (21, 22):                      # KEEP_DAYS is 3 here: its own day and two more
        clear_img(board)
        card, = refresh.with_carry([], DEC(day))
        assert card["id"] == "id-x" and card["carried"] == "2026-12-20"
        assert card["notes"] == ["Card kept from the 2026-12-20 deck: a card you have not used stays in Earlier days for 3 days."]
        assert [im["path"] for im in card["images"]] == ["img/yt-id-x-0.jpg", "img/yt-id-x-1.jpg"]
        assert not {"carriedFrom", "deckPos"} & set(card)
    assert "carried 1 unused card(s) from the last 3 days' decks" in capsys.readouterr().out
    clear_img(board)
    assert refresh.with_carry([], DEC(23)) == []
    assert not list((board / "carry" / "img").iterdir())


def test_the_best_of_a_deck_is_kept_and_no_more(board, monkeypatch):
    monkeypatch.setattr(refresh, "KEEP_PER_DECK", 4)
    monkeypatch.setattr(refresh, "KEEP_PER_SPEAKER", 2)
    rows = [twitch(board, 1, "held", voiceHold=True), twitch(board, 2, "doubt", standalone="voice_doubt"),
            twitch(board, 3, "setup", standalone="needs_setup"), twitch(board, 4, "one"), twitch(board, 5, "two"),
            twitch(board, 6, "three"), twitch(board, 7, "other", speaker="fns"),
            twitch(board, 8, "soon", speaker="fns", shelf="days"), twitch(board, 9, "last", speaker="tenz")]
    assert refresh.keep_best(rows, DEC(20)) == 4
    # tarik's best two, FNS's best, then TenZ: "soon" goes stale, so it ranks after every lasting card.
    assert carry_ids(board) == ["id-last", "id-one", "id-other", "id-two"]


def test_a_quote_that_goes_stale_is_shown_for_fewer_mornings(board, monkeypatch):
    monkeypatch.setattr(refresh, "KEEP_DAYS", 7)
    refresh.with_carry([twitch(board, 1, "lasting"), twitch(board, 2, "tonight", shelf="hours"),
                        twitch(board, 3, "saturday", shelf="days")], DEC(20))
    shown = {}
    for day in range(21, 28):
        clear_img(board)
        shown[day] = [r["id"][3:] for r in refresh.with_carry([], DEC(day))]
    assert shown == {21: ["lasting", "tonight", "saturday"], 22: ["lasting", "saturday"], 23: ["lasting"],
                     24: ["lasting"], 25: ["lasting"], 26: ["lasting"], 27: []}


def test_earlier_days_is_full_not_endless_and_the_newest_deck_comes_first(board, monkeypatch, capsys):
    monkeypatch.setattr(refresh, "KEEP_SHOWN", 3)
    refresh.with_carry([twitch(board, i, f"old{i}") for i in (1, 2)], DEC(19))
    clear_img(board)
    video = row(board, 4, "video", "2026-12-19")
    refresh.with_carry([video, *[twitch(board, i, f"new{i}", speaker="fns") for i in (5, 6)]], DEC(20))
    clear_img(board)
    rows = refresh.with_carry([twitch(board, 1, "today", speaker="tenz")], DEC(21))
    # The YouTube card always has a place; today's cards come first and are numbered first.
    assert [(r["n"], r["id"]) for r in rows] == [(1, "id-today"), (2, "id-new5"), (3, "id-new6"), (4, "id-video")]
    assert "(2 more wait in carry/)" in capsys.readouterr().out
    assert {"id-old1", "id-old2"} <= set(carry_ids(board))


def test_a_kept_card_of_a_speaker_he_took_off_is_not_shown(board, monkeypatch):
    refresh.with_carry([twitch(board, 1, "x", speaker="gone")], DEC(20))
    monkeypatch.setattr(refresh, "removed_speaker", lambda r: r.get("speaker") == "gone")
    clear_img(board)
    assert refresh.with_carry([], DEC(21)) == []


def test_a_kept_cards_link_is_looked_at_again_and_its_time_checked_once(board, monkeypatch):
    refresh.with_carry([twitch(board, 1, "x", at=100), twitch(board, 2, "y", at=50, atCheck="ok")], DEC(20))
    asked = []

    def check(rows):
        asked.append([r["id"] for r in rows])
        for r in rows:
            r.update(at=280, deckAt=100, atCheck="moved", notes=[*r["notes"], "VOD time moved +3:00"])

    monkeypatch.setattr(refresh, "check_vod_times", check)
    monkeypatch.setattr(refresh, "live_twitch", lambda vods: {"1002"})   # the first card's stream is gone
    clear_img(board)
    first, second = refresh.with_carry([], DEC(21))
    assert (first["alive"], second["alive"]) == (False, True)
    assert first["at"] == 280 and asked == [["id-x"]]
    kept = json.loads((board / "carry" / "id-x.json").read_text())
    assert (kept["at"], kept["deckAt"], kept["atCheck"]) == (280, 100, "moved")
    assert kept["notes"] == ["VOD time moved +3:00"]          # not the kept-from note
    clear_img(board)
    assert refresh.with_carry([], DEC(22))[0]["at"] == 280 and len(asked) == 1


def test_a_kept_topup_card_not_in_english_is_left_off(board, capsys):
    (board / "carry" / "img").mkdir(parents=True)
    (board / "carry" / "pt.json").write_text(json.dumps({
        "n": 9, "id": "pt", "speaker": "lukxo", "text": PT, "vod": TW + "444", "notes": [], "thumbs": [],
        "images": [], "date": "2026-12-20", "uploaded": "", "carriedFrom": "2026-12-20", "topupDay": "2026-12-20"}))
    assert refresh.with_carry([], DEC(21)) == []
    assert "left off 1 carried card(s) not in English: lukxo" in capsys.readouterr().out


def test_a_topup_card_never_shows_twice(board, monkeypatch):
    said = '"we were never going to win that map and everybody knew it"'
    _evening_topup(board, monkeypatch, [_deck_card(2, "late", said, TW + "222")])
    # An older kept card cutting the same stretch: the top-up's copy stands for both.
    (board / "carry" / "old.json").write_text(json.dumps({
        "n": 7, "id": "old", "speaker": "sliggytv", "text": '"honestly we were never going to win that map and everybody knew it"',
        "vod": TW + "222", "notes": [], "thumbs": [], "images": [], "date": "2026-12-19", "uploaded": "",
        "carriedFrom": "2026-12-19", "topupDay": "2026-12-20"}))
    clear_img(board)
    assert [r["id"] for r in refresh.with_carry([], DEC(21))] == ["late"]
    # Today's deck cut it again: today's card stands for it and the kept one stays off.
    recut = row(board, 1, "tw", "2026-12-21")
    recut["vod"], recut["text"] = TW + "222", '"we were never going to win that map and everybody knew it, honestly"'
    refresh.ensure_key(recut)
    clear_img(board)
    assert [r["id"] for r in refresh.with_carry([recut], DEC(21))] == ["id-tw"]


def test_a_name_repair_does_not_write_the_topup_note_back_to_carry(tmp_path):
    kept_note = "Top-up card kept from the 2026-12-20 top-up (new since 07:48 that day): a card a top-up adds stays up one more morning."
    card = {"n": 5, "id": "abc", "text": "Terka said it", "notes": ["'Terka' is not in roster.json", kept_note]}
    (tmp_path / "desk-data.json").write_text(json.dumps([card]))
    (tmp_path / "carry").mkdir()
    (tmp_path / "carry" / "abc.json").write_text(json.dumps({**card, "notes": [], "topupDay": "2026-12-20"}))
    repairs = tmp_path / "repairs.json"
    repairs.write_text(json.dumps([{"n": 5, "was": "Terka", "now": "Derke", "flag": ""}]))
    subprocess.run([sys.executable, str(Path(__file__).with_name("apply_names.py")), str(repairs)],
                   check=True, capture_output=True, env={**os.environ, "QUOTE_BOARD_HOME": str(tmp_path)})
    kept = json.loads((tmp_path / "carry" / "abc.json").read_text())
    assert kept["text"] == "Derke said it" and kept["topupDay"] == "2026-12-20"
    assert not any(n.startswith("Top-up card kept from") for n in kept["notes"])


def test_kept_cards_previews_shrink_before_any_is_left_off(board, monkeypatch, capsys):
    # 20 Dec: the rebuilt deck's top-up added 123 cards to a 100-card page; the next morning's
    # deck had 243 of its own, and half the kept cards no longer fit the page at full preview size.
    (board / "carry" / "img").mkdir(parents=True)
    for i in range(3):
        (board / "carry" / f"k{i}.json").write_text(json.dumps({
            "n": i + 1, "id": f"k{i}", "speaker": "sliggytv", "text": f'"kept card number {i} says something new {i}"',
            "vod": TW + f"5{i}", "notes": [], "thumbs": [_thumb(seed=i), _thumb(seed=10 + i)], "images": [],
            "date": "2026-12-20", "uploaded": "", "carriedFrom": "2026-12-20", "topupDay": "2026-12-20"}))
    full = sum(len(json.dumps(json.loads(p.read_text()))) + 200 for p in (board / "carry").glob("k*.json"))
    today = [row(board, 1, "todayaaaaaa", "2026-12-21")]
    monkeypatch.setattr(refresh, "MAX_PAGE_BYTES", refresh.PAGE_MARGIN + len(json.dumps(today)) + full // 2)
    rows = refresh.with_carry(today, DEC(21))
    assert [r["id"] for r in rows] == ["id-todayaaaaaa", "k0", "k1", "k2"]
    assert len(json.dumps(rows[1:])) < full // 2
    assert "shrank 6 thumbnails of carried cards" in capsys.readouterr().out


def test_a_topup_youtube_or_x_card_is_kept_as_one(board, monkeypatch):
    post = _deck_card(2, "xpost", '"we were never going to win that map and everybody knew it"', X + "2133696984221643218")
    post["uploaded"] = "2026-12-20"
    _evening_topup(board, monkeypatch, [post])
    assert json.loads((board / "carry" / "xpost.json").read_text())["topupDay"] == "2026-12-20"
    for day in (21, 22):
        clear_img(board)
        carried = refresh.with_carry([], DEC(day))
        assert [r["id"] for r in carried] == ["xpost"], day
        assert carried[0]["notes"][-1].startswith("YouTube card kept from the 2026-12-20 deck (uploaded 2026-12-20)")
    clear_img(board)
    assert refresh.with_carry([], DEC(23)) == []


# ---------------------------------------------------------- the cloud desk job (board/cloud_desk.py, 21 Dec 2026)

def test_the_cloud_job_takes_the_twitch_app_from_its_environment_and_the_mac_from_gcloud(monkeypatch):
    def no_gcloud(*a, **kw):
        raise AssertionError("gcloud must not run when the job hands over the secrets")

    monkeypatch.setenv("TWITCH_CLIENT_ID", "id-from-env")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "secret-from-env")
    monkeypatch.setattr(refresh.subprocess, "run", no_gcloud)
    assert refresh.twitch_app() == ("id-from-env", "secret-from-env")

    asked = []
    monkeypatch.delenv("TWITCH_CLIENT_ID")
    monkeypatch.delenv("TWITCH_CLIENT_SECRET")
    monkeypatch.setattr(refresh.subprocess, "run", lambda cmd, **kw: asked.append(cmd) or subprocess.CompletedProcess(
        cmd, 0, stdout=cmd[-1].split("=")[1] + "\n"))
    assert refresh.twitch_app() == ("twitch-client-id", "twitch-client-secret")
    assert [c[:4] for c in asked] == [["gcloud", "secrets", "versions", "access"]] * 2


def test_the_cloud_job_reads_the_transcripts_off_the_state_mount(board, monkeypatch):
    said = ("Is this a tier 1 matchup? Not at the moment. The double pistol. "
            "Which two teams are looking most likely to go to kick off?")
    words = [{"text": t, "start": 100 + i, "end": 100.5 + i} for i, t in enumerate(said.split())]
    work = board / "state" / "work"
    work.mkdir(parents=True)
    (work / "n-sliggytv-123.json").write_text(json.dumps({"words": words}))
    (work / "batch-123.json").write_text("{}")

    def no_gcloud(*a, **kw):
        raise AssertionError("the job has no gcloud")

    monkeypatch.setattr(refresh, "STATE_DIR", str(board / "state"))
    monkeypatch.setattr(refresh, "TRANSCRIPTS", board / "transcripts")
    monkeypatch.setattr(refresh.subprocess, "run", no_gcloud)
    assert refresh._transcript_paths() == {"123": str(work / "n-sliggytv-123.json")}
    row = {"n": 1, "vod": "https://www.twitch.tv/videos/123", "at": 100,
           "text": '🎙️ Sliggy on the level: "Is this a tier 1 matchup? Not at the moment. The double pistol."'}
    assert refresh.follow_ups([row]) == 1
    assert row["after"].startswith("Which two teams")
    assert (board / "transcripts" / "n-sliggytv-123.json").is_file()
