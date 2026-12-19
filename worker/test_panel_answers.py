"""Panels credited answer by answer, from the text alone.

George, 18 Dec 2026: a line is credited only where the text says who is talking (the question
that names the person, or the person naming himself), never by voice or looks, and a passage the
text cannot tie to one person makes no card.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

import panel_answers as pa  # noqa: E402

ROSTER = {
    "teams": {
        "FNC": {"name": "FNATIC", "aliases": ["Fnatic"]},
        "G2": {"name": "G2 Esports", "aliases": ["G2"]},
    },
    "players": [
        {"handle": "marteen", "real_name": "Martin Patek", "team": "FNC", "flag": "🇨🇿",
         "flag_verified": True, "role": "player"},
        {"handle": "Boaster", "real_name": "Jake Howlett", "team": "FNC", "flag": "🇬🇧",
         "flag_verified": True, "role": "player"},
        {"handle": "valyn", "real_name": "Jacob Batio", "team": "G2", "flag": "🇺🇸",
         "flag_verified": True, "role": "player"},
    ],
}


def words_of(text: str, start: float = 0.0, step: float = 0.4) -> list[dict]:
    out = []
    for i, w in enumerate(text.split()):
        t = start + i * step
        out.append({"text": w, "start": round(t, 2), "end": round(t + step * 0.9, 2)})
    return out


QUESTION = "Martin, how did you go from Gentle Mates to Fnatic?"
ANSWER = ("Well, I left because I didn't believe in the project, and the management was the "
          "biggest reason I left. Honestly I'm happy here now and I think we can win it all.")
HANDOVER = "What about you, Jake? Yeah, for me it's a different thing, I came back home."


def proposal(**over) -> dict:
    p = {"who": "marteen", "basis": "named question", "name_words": "Martin",
         "question_quote": QUESTION,
         "answer_first_words": "Well, I left because I didn't believe",
         "answer_last_words": "for me it's a different thing, I came back home.",
         "first_person_words": "I didn't believe in the project"}
    p.update(over)
    return p


def test_a_team_panel_room_holds_that_team_only():
    members = pa.room("alotalksesports", "The Entire FNATIC Roster reflects on their win over G2",
                      "", roster=ROSTER, only_team="FNATIC")
    assert {m.handle for m in members} == {"marteen", "Boaster"}


def test_an_open_room_takes_every_team_the_title_names():
    members = pa.room("Sentinels", "We Talk DRAMA with FNATIC and G2 Esports", "", roster=ROSTER)
    assert {m.handle for m in members} == {"marteen", "Boaster", "valyn"}


def test_a_named_question_credits_the_answer_and_a_handover_ends_it():
    words = words_of(" ".join([QUESTION, ANSWER, HANDOVER]))
    members = pa.room("x", "", "", roster=ROSTER, only_team="FNATIC")
    labels = [None] * len(words)          # the cloud: no voice at all
    spans, dropped = pa.verify([proposal()], words, members, labels)
    assert not dropped, dropped
    (span,) = spans
    assert span["who"] == "marteen" and span["voice"] is None
    said = " ".join(w["text"] for w in words[span["a"][0]:span["a"][1]])
    assert said.startswith("Well, I left") and said.endswith("win it all.")
    assert "Jake" not in said and "came back home" not in said


def test_a_question_to_two_people_credits_nobody():
    q = "Martin and Jake, how did you two go from Gentle Mates to Fnatic?"
    words = words_of(" ".join([q, ANSWER]))
    members = pa.room("x", "", "", roster=ROSTER, only_team="FNATIC")
    spans, dropped = pa.verify([proposal(question_quote=q, answer_last_words="we can win it all.")],
                               words, members, [None] * len(words))
    assert not spans
    assert dropped[0]["dropped"] == "the question names more than one person"


def test_an_answer_that_names_him_is_somebody_else_talking():
    answer = ANSWER.replace("Honestly I'm happy", "Honestly Martin is happy")
    words = words_of(" ".join([QUESTION, answer]))
    members = pa.room("x", "", "", roster=ROSTER, only_team="FNATIC")
    spans, dropped = pa.verify([proposal(answer_last_words="we can win it all.")],
                               words, members, [None] * len(words))
    assert not spans
    assert "so someone else is talking" in dropped[0]["dropped"]


def test_an_opponent_is_not_in_a_team_panel_room():
    q = "Valyn, how did you go from Gentle Mates to Fnatic?"
    words = words_of(" ".join([q, ANSWER]))
    members = pa.room("x", "", "", roster=ROSTER, only_team="FNATIC")
    spans, dropped = pa.verify([proposal(who="valyn", question_quote=q,
                                         answer_last_words="we can win it all.")],
                               words, members, [None] * len(words))
    assert not spans and dropped[0]["dropped"] == "not in the room roster"


def test_handover_cut_leaves_an_answer_with_no_question_alone():
    words = words_of(ANSWER)
    members = pa.room("x", "", "", roster=ROSTER, only_team="FNATIC")
    assert pa.handover_cut(words, 0, len(words), members, "marteen") == len(words)


def test_a_question_naming_nobody_else_does_not_cut():
    words = words_of("I think we can win. Why not, right? It is our year.")
    members = pa.room("x", "", "", roster=ROSTER, only_team="FNATIC")
    assert pa.handover_cut(words, 0, len(words), members, "marteen") == len(words)


def test_run_resumes_without_cutting_an_answer_twice(tmp_path, monkeypatch):
    words = words_of(" ".join([QUESTION, ANSWER]))
    transcript = tmp_path / "n-clip-abc.json"
    transcript.write_text(json.dumps({"vodUrl": "u", "words": words}))
    monkeypatch.setattr(pa, "load_roster", lambda path=None: ROSTER)
    proposals = tmp_path / "p-clip-abc.json"
    proposals.write_text(json.dumps([proposal(answer_last_words="we can win it all.")]))
    calls = []

    def cut(span, words, url, title, transcript, work, env, stem, **kw):
        calls.append(stem)
        out = work / f"c-clip-{stem}.json"
        out.write_text("{}")
        return out, {"quotes": [{"verbatimQuote": "the management was the biggest reason I left",
                                 "startSeconds": 10.0, "endSeconds": 14.0}]}

    monkeypatch.setattr(pa, "cut_span", cut)
    url = "https://www.youtube.com/watch?v=abc"
    first = pa.run(url, transcript, "The Entire FNATIC Roster reflects", "alotalksesports",
                   work=tmp_path, env={"OPENAI_API_KEY": "unused"}, team="FNATIC",
                   proposals_path=proposals)
    assert first["complete"] and first["cards"] == 1 and len(first["batches"]) == 1
    batch = json.loads(Path(first["batches"][0]).read_text())
    (q,) = batch["quotes"]
    assert q["panelAnswer"]["named"].lower() == "martin"
    assert q["clipChannel"] == "alotalksesports" and q["sourceKind"] == "clip"
    again = pa.run(url, transcript, "The Entire FNATIC Roster reflects", "alotalksesports",
                   work=tmp_path, env={"OPENAI_API_KEY": "unused"}, team="FNATIC",
                   proposals_path=proposals)
    assert calls == [calls[0]]            # not cut a second time
    assert again["batches"] == [] and again["earlier"] == first["batches"]


def test_run_stops_at_the_deadline_and_says_so(tmp_path, monkeypatch):
    import time

    words = words_of(" ".join([QUESTION, ANSWER]))
    transcript = tmp_path / "n-clip-abc.json"
    transcript.write_text(json.dumps({"vodUrl": "u", "words": words}))
    monkeypatch.setattr(pa, "load_roster", lambda path=None: ROSTER)
    proposals = tmp_path / "p-clip-abc.json"
    proposals.write_text(json.dumps([proposal(answer_last_words="we can win it all.")]))
    monkeypatch.setattr(pa, "cut_span", lambda *a, **k: pytest.fail("no time left to cut"))
    result = pa.run("https://www.youtube.com/watch?v=abc", transcript, "t", "alotalksesports",
                    work=tmp_path, env={"OPENAI_API_KEY": "unused"}, team="FNATIC",
                    proposals_path=proposals, deadline=time.monotonic() + 10)
    assert result["complete"] is False and result["batches"] == []


@pytest.mark.parametrize("question", [
    "I mean, what Martin is saying is he wanted to leave,",
    "Like Martin said, the project was not good enough.",
    "Martin's thing was always the project, right?",
])
def test_a_name_said_about_him_does_not_hand_him_the_floor(question):
    """Heretics, 18 Dec 2026: "I mean, what Benji is saying is he wanted Kix," credited the next
    words to Benji. Somebody talking about him is not somebody asking him."""
    words = words_of(" ".join([question, ANSWER]))
    members = pa.room("x", "", "", roster=ROSTER, only_team="FNATIC")
    spans, dropped = pa.verify([proposal(question_quote=question, answer_last_words="we can win it all.")],
                               words, members, [None] * len(words))
    assert not spans
    assert dropped[0]["dropped"] == "the question talks about him, not to him"


@pytest.mark.parametrize("question", [
    "Martin, is it true you left because of the project?",
    "And this question is for you, Martin. How did you go from Gentle Mates to Fnatic?",
    "So what do you think about the project Martin?",
])
def test_a_name_said_to_him_still_credits(question):
    words = words_of(" ".join([question, ANSWER]))
    members = pa.room("x", "", "", roster=ROSTER, only_team="FNATIC")
    spans, dropped = pa.verify([proposal(question_quote=question, answer_last_words="we can win it all.")],
                               words, members, [None] * len(words))
    assert spans and not dropped, dropped


TAKE = "This is why I consider valyn one of the greatest smokes of all time bro"


def _batch(path, quotes, **extra):
    path.write_text(json.dumps({"quotes": [{"verbatimQuote": q} for q in quotes], **extra}))


def test_carried_cards_are_the_vods_twitch_batch_and_other_uploads_of_it(tmp_path):
    _batch(tmp_path / "c-shanks_ttv-2956917528.json", [TAKE])
    _batch(tmp_path / "c-clip-AAAAAAAAAAA-shanks_ttv-100.json", ["Leviathan is insane bro I was watching them play today"],
           streamSpan={"login": "shanks_ttv", "vod": "2956917528", "vodAt": 3.0})
    _batch(tmp_path / "c-clip-BBBBBBBBBBB-shanks_ttv-5.json", ["a card from a different stream of his entirely here"],
           streamSpan={"login": "shanks_ttv", "vod": "2950000000", "vodAt": 3.0})
    got = pa.carried_cards(tmp_path, "shanks_ttv", "2956917528", "CCCCCCCCCCC")
    assert sorted(w for w, _ in got) == ["another upload (AAAAAAAAAAA)", "shanks_ttv's Twitch VOD 2956917528"]
    # the upload being cut never counts against itself
    assert len(pa.carried_cards(tmp_path, "shanks_ttv", "2956917528", "AAAAAAAAAAA")) == 1
    mine = pa._phrases("Sam, that's why. " + TAKE.replace("bro", "honestly"))
    assert any(mine & other for _, other in got)


def test_twitch_cards_read_his_vods_inside_the_window_only(tmp_path):
    _batch(tmp_path / "c-shanks_ttv-2956917528.json", [TAKE])
    _batch(tmp_path / "c-shanks_ttv-2900000000.json", [TAKE])
    _batch(tmp_path / "c-sliggytv-2956917000.json", [TAKE])
    got = pa.twitch_cards(tmp_path, "shanks_ttv", 2956000000, 2957000000)
    assert [w for w, _ in got] == ["shanks_ttv's Twitch VOD 2956917528"]


def test_a_flag_marks_a_named_player_or_team():
    assert pa._FLAG.search("This is why I consider valyn 🇺🇸 one of the greatest")
    assert not pa._FLAG.search("He's a pro, man. He's good. Dude, give him some time.")


TH_ROSTER = {
    "teams": {"TH": {"name": "Team Heretics", "aliases": ["Heretics"]},
              "FNC": {"name": "FNATIC", "aliases": ["Fnatic"]}},
    "players": [
        {"handle": "hiro", "team": "TH", "flag": "🇹🇷", "flag_verified": True, "role": "player"},
        {"handle": "benjyfishy", "team": "TH", "flag": "🇬🇧", "flag_verified": True, "role": "player"},
        {"handle": "kaajak", "team": "FNC", "flag": "🇵🇱", "flag_verified": True, "role": "player"},
    ],
}


def test_a_nickname_counts_in_a_panel_that_names_the_player():
    members = pa.room("HereticsValorant", "Meet Heretics New Valorant Roster",
                      "benjyfishy, RieNs, chloric, hiro and Jamelinho: one hour", roster=TH_ROSTER)
    assert pa.resolve("Hero", members).handle == "hiro"
    assert pa.resolve("Hera", members).handle == "hiro"


def test_a_nickname_never_counts_where_the_player_is_not_named():
    # hiro is in the room (a Heretics video), but nothing in the title or description names him,
    # so "hero" is just the word.
    members = pa.room("HereticsValorant", "This has been Heretics 2026 Voice Comms",
                      "Every call, every clutch", roster=TH_ROSTER)
    assert any(m.handle == "hiro" for m in members)
    assert pa.resolve("Hero", members) is None


def test_a_named_question_with_a_nickname_credits_the_answer():
    members = pa.room("alotalksesports", "The new FNATIC roster talks about their offseason",
                      "I interviewed the new FNATIC roster (valyn, Minny, Cloud, kaajak, marteen)",
                      roster=TH_ROSTER, only_team="FNATIC")
    q = "And this question is for you, Kayak. How has the offseason been?"
    a = ("Honestly I think it has been really good for me, I worked a lot on my own game and "
         "I feel ready for the new season with this team.")
    words = words_of(" ".join([q, a]))
    spans, dropped = pa.verify([proposal(who="kaajak", question_quote=q,
                                         answer_first_words="Honestly I think it has been",
                                         answer_last_words="new season with this team.",
                                         first_person_words="I worked a lot on my own game")],
                               words, members, [None] * len(words))
    assert spans and not dropped, dropped


def test_deck_cards_are_read_from_the_last_seven_decks_and_a_missing_one_is_skipped():
    import datetime as dt
    pa._DECK_CACHE.clear()
    asked = []

    def fetch(url):
        asked.append(url)
        if url.endswith("2026-12-19.json"):
            return {"cards": [{"text": "🎙️ Shanks:\n\n\"" + TAKE + "\""}]}
        raise OSError("404")

    got = pa.deck_cards(days=7, today=dt.date(2026, 12, 19), fetch=fetch)
    assert len(asked) == 7 and asked[0].endswith("/decks/2026-12-19.json")
    assert [w for w, _ in got] == ["the 2026-12-19 deck"]
    assert pa._phrases(TAKE) & got[0][1]
    pa._DECK_CACHE.clear()
