"""The card and run layer: what a card says, and what the run refuses to ship."""

import json
from collections import Counter
from pathlib import Path

import pytest

from politics import asr, models, run, rails
from politics.models import Binding, Candidate, Episode, TWord, Turn


@pytest.fixture(autouse=True)
def private_data(monkeypatch, tmp_path):
    """No test reads the live data folder, so a vetted pool built there changes no result here."""
    monkeypatch.setattr(models, "DATA", tmp_path / "data")
    # No test calls the translation model: English is the original, marked.
    monkeypatch.setattr(run.chooser, "translate", lambda texts, lang: [f"EN {t}" for t in texts])
    # No test looks a podcast up on YouTube; the video-link rule has its own tests.
    monkeypatch.setenv("POLITICS_REQUIRE_VIDEO", "0")
    return tmp_path / "data"


def episode(**overrides):
    fields = dict(
        id="france-inter-8h20-abc", feed="france-inter-8h20", show="France Inter, L'Invité de 8h20",
        title="Thierry Breton : la confiance", published="2026-11-09", lang="fr",
        page_url="https://example.test/page", media_url="https://cdn.example.test/a.mp3?x=1", seconds=1301,
    )
    fields.update(overrides)
    return Episode(**fields)


YT = "https://www.youtube.com/watch?v=JcDtAVSC7xo"


def test_card_text_french_prints_english_only_one_sentence_a_line():
    text = run.card_text("Thierry Breton", "on Europe's reply", "Really?", ["We will act. We will not wait."],
                         "France Inter, L'Invité de 8h20", "2026-11-09", "fr", "🇫🇷")
    assert text == (
        '🎙️ Thierry Breton 🇫🇷 on Europe\'s reply:\n\nQ: "Really?"\n\n"We will act.\n\nWe will not wait."\n\n'
        "[France Inter, L'Invité de 8h20, Nov 9, translated from French]"
    )
    assert "Translation" not in text


def test_card_text_leaves_out_q_and_marks_a_cut():
    text = run.card_text("Donald Trump", "tariffs", "", ["We won. It was big.", "They lost."], "White House", "2026-11-06")
    assert text == '🎙️ Donald Trump on tariffs:\n\n"We won.\n\nIt was big...\n\nThey lost."\n\n[White House, Nov 6]'
    assert "Q:" not in text


def test_print_plan_takes_whole_sentences_only():
    quote = "One thing. Two things here. Three. Four is the point. Five."
    printed, notes = run.print_plan(quote, ["Two things here. Three.", "Five."])
    assert printed == ["Two things here. Three.", "Five."]
    assert any(n.startswith("Cut:") for n in notes)
    printed, notes = run.print_plan(quote, ["Two things"])
    assert printed == [quote] and notes[0].startswith("Print plan dropped")


def test_print_plan_never_widens_a_short_cut():
    printed, notes = run.print_plan("A one. B two. C three. D four.", ["B two."])
    assert printed == ["B two."]
    assert notes[0].startswith("Short card")


def test_honorific_and_surname_find_a_governor():
    roster = [{"name": "Josh Shapiro", "aliases": [], "flag": "🇺🇸", "verified": True, "office": "Governor of Pennsylvania"},
              {"name": "Ben Shapiro", "aliases": [], "flag": "🇺🇸", "verified": True, "office": "", "role": "host"}]
    text, done = run.add_flags("not Governor Shapiro and not Shapiro alone", roster)
    assert text == "not Governor Shapiro 🇺🇸 and not Shapiro alone" and done == {"Josh Shapiro"}
    assert run.unflagged_names("But I told Steve Witkoff.", set()) == ["Steve Witkoff"]


def test_a_skipped_but_is_flagged_for_review():
    _, notes = run.print_plan("We will win. But only if they vote. Then we go. Done now.", ["We will win.", "Then we go. Done now."])
    assert any(n.startswith("Check the cut") and "But only" in n for n in notes)


def test_flags_come_only_from_the_verified_roster():
    roster = [{"name": "Benjamin Netanyahu", "aliases": [], "flag": "🇮🇱", "verified": True},
              {"name": "Yossi Cohen", "aliases": [], "flag": "🇮🇱", "verified": True},
              {"name": "Someone Unverified", "aliases": [], "flag": "🇫🇷", "verified": False}]
    text, done = run.add_flags("Netanyahu's plan and Cohen and Someone Unverified.", roster)
    assert text == "Netanyahu 🇮🇱's plan and Cohen and Someone Unverified."
    assert done == {"Benjamin Netanyahu"}


def test_links_land_two_seconds_early_and_never_negative():
    assert run.link_for(episode(media_url=YT), 100) == YT + "&t=98s"
    assert run.link_for(episode(media_url=YT), 1) == YT + "&t=0s"
    assert run.link_for(episode(), 100) == "https://cdn.example.test/a.mp3?x=1#t=98"


def test_card_id_is_sha256_prefix():
    import hashlib

    assert run.card_id("ep", 12.5, "Q") == hashlib.sha256(b"ep12.5Q").hexdigest()[:12]


def test_retry_after_reads_provider_wording():
    assert run.retry_after("Please try again in 1h2m3.5s. Need more") == 3723.5
    assert run.retry_after("Please try again in 42s.") == 42.0
    assert run.retry_after("400 bad request") is None


def test_clean_removes_keys():
    assert "gsk_abcdefgh" not in run.clean("failed with gsk_abcdefghij")


def test_vocab_puts_this_episode_last():
    ep = episode(title="Le Grand Jury de Jean-Noël Barrot", description="Avec Olivier Bost et Thomas Despré.")
    vocab = run.build_vocab(ep, {"principal": "Donald Trump"}, [{"name": "Marine Le Pen"}])
    names = vocab.split(", ")
    assert names[0] == "Marine Le Pen"
    assert names[-1] == "Donald Trump"
    assert "Jean-Noël Barrot" in names and "Olivier Bost" in names


def test_groq_prompt_never_sent_and_limit_counts_bytes():
    assert asr.BACKENDS["groq"]["sends_prompt"] is False
    assert asr.BACKENDS["whisper-1"]["sends_prompt"] is True
    prompt = asr._prompt(", ".join(["Élisabeth Borne"] * 200))
    assert len(prompt.encode("utf-8")) <= 896
    assert prompt.startswith("Élisabeth Borne")


def test_office_only_when_verified():
    roster = [
        {"name": "A Person", "aliases": ["Mr Person"], "office": "Mayor", "verified": True},
        {"name": "B Person", "aliases": [], "office": "Minister", "verified": False},
    ]
    assert run.verified_office("Mr Person", roster) == "Mayor"
    assert run.verified_office("B Person", roster) == ""
    assert run.verified_office("Nobody Here", roster) == ""


def test_fit_is_evidence_with_reasons():
    plain, reasons = run.fit_of(Candidate(episode_id="e", quote="This is a fine speech about the country."), None)
    assert plain == 0 and reasons == []
    rich = Candidate(episode_id="e", quote="I will run, and there is a 60 percent chance by next spring.")
    fit, reasons = run.fit_of(rich, {"title": "Presidential Election Winner 2028", "url": "u", "price": 0.4})
    assert fit == 100
    assert any("probability" in r for r in reasons)
    assert any("named race" in r for r in reasons)
    assert any("commitment" in r for r in reasons)


def test_french_commitment_and_date_score():
    fit, reasons = run.fit_of(Candidate(episode_id="e", quote="Je vais me présenter en 2027."), None)
    assert fit >= 35 and any("commitment" in r for r in reasons)


def test_doubt_only_on_overlapping_bad_segments():
    segments = [{"start": 0, "end": 5, "compression_ratio": 3.0}, {"start": 6, "end": 9, "avg_logprob": -0.1}]
    assert run.doubts_asr(segments, 1, 2)
    assert not run.doubts_asr(segments, 6, 8)


def test_seam_only_refuses_unaligned_joins():
    assert run.crosses_bad_seam([{"at": 50.0, "method": "timestamp"}], 40, 60)
    assert not run.crosses_bad_seam([{"at": 50.0, "method": "aligned"}], 40, 60)
    assert not run.crosses_bad_seam([{"at": 90.0, "method": "timestamp"}], 40, 60)


def test_rail_refuses_a_quote_across_a_transcript_hole():
    words = [TWord("Hello", 0.0, 0.4), TWord("there.", 0.5, 0.9), TWord("Again.", 40.0, 40.4)]
    candidate = Candidate(episode_id="e", quote="Hello there. Again.", start=0.0, end=40.4)
    ep = episode(feed="grand-jury", title="x", description="")
    binding = Binding(name="A B", cluster="SPK_0", anchor="host_introduction")
    turns = [Turn("SPK_0", 0.0, 41.0)]
    rails.apply_rails(candidate, ep, words, turns, binding)
    assert candidate.refused.startswith("verbatim: the quote bridges")


@pytest.fixture
def card_world(monkeypatch, tmp_path):
    from PIL import Image

    photo = tmp_path / "p.jpg"
    Image.new("RGB", (1000, 1400), (20, 30, 40)).save(photo, "JPEG")
    monkeypatch.setattr(run.photos, "photos_for", lambda name, n=2: [
        {"path": str(photo), "bytes": 1, "licence": "CC BY 4.0", "credit": "X", "source": "https://w", "width": 1000, "height": 1400}
    ])
    monkeypatch.setattr(run.photos, "flickr_for", lambda name, n=8: [])
    monkeypatch.setattr(run.market_data, "match_market", lambda quote, hint, markets: {
        "title": "Next French Presidential Election", "url": "https://polymarket.com/event/x", "price": 0.2,
        "match_terms": ["x"], "match_coverage": 1.0})
    return tmp_path


CANDIDATE = dict(episode_id="france-inter-8h20-abc", quote="Nous allons agir.", question="Vraiment ?", subject="on Europe",
                 translation="We will act.", market_hint="", why="Stakes.", start=100.5, end=103.0)
BINDING = Binding(name="Thierry Breton", cluster="SPK_2", anchor="host_introduction", evidence="SPK_0: hi", share=0.77)


def test_build_card_full(card_world):
    card, held = run.build_card(episode(), BINDING, Candidate(**CANDIDATE), [{"name": "Thierry Breton", "office": "", "verified": False}],
                                [], {"segments": [], "seams": []}, card_world / "out")
    assert held == "" and card is not None
    assert card.at == 100
    assert card.link.endswith("#t=98")
    assert card.market == {"title": "Next French Presidential Election", "url": "https://polymarket.com/event/x", "price": 0.2}
    assert run.PODCAST_NOTE in card.notes
    assert "polymarket" not in card.text.lower() and "0.2" not in card.text
    assert card.images[0]["path"] == f"img/pol-{card.id}-0.jpg"
    assert set(card.images[0]) == {"path", "bytes", "licence", "credit", "source"}
    assert (card_world / "out" / card.images[0]["path"]).exists()
    assert card.thumbs[0].startswith("data:image/jpeg;base64,")
    assert card.office == ""


def test_no_photo_is_held_out_never_a_graphic(card_world, monkeypatch):
    monkeypatch.setattr(run.photos, "photos_for", lambda name, n=2: [])
    card, held = run.build_card(episode(), BINDING, Candidate(**CANDIDATE), [], [], {}, card_world / "out")
    assert card is None and held == "no_photo"


def test_polymarket_in_the_quote_is_held_out(card_world):
    row = {**CANDIDATE, "quote": "On Polymarket this is priced wrong."}
    card, held = run.build_card(episode(), BINDING, Candidate(**row), [], [], {}, card_world / "out")
    assert card is None and held == "card_polymarket_mention"


def test_unaligned_seam_is_held_out(card_world):
    card, held = run.build_card(episode(), BINDING, Candidate(**CANDIDATE), [], [],
                                {"seams": [{"at": 101.0, "method": "timestamp"}]}, card_world / "out")
    assert card is None and held == "verbatim_seam"


def test_a_failing_feed_does_not_stop_the_run(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "DATA", tmp_path)
    monkeypatch.setattr(run.models, "DATA", tmp_path)
    monkeypatch.setattr(run.market_data, "politics_markets", lambda *a, **k: [])
    monkeypatch.setattr(run.sources, "load_feeds", lambda: [{"id": "bad"}, {"id": "good"}])

    def fetch(feed):
        if feed["id"] == "bad":
            raise run.sources.SourceError("blocked")
        return [episode(id="good-1", feed="good")]

    monkeypatch.setattr(run.sources, "fetch_feed", fetch)
    monkeypatch.setattr(run, "process_episode", lambda *a, **k: ({"id": "good-1", "status": "no_cards"}, [], Counter({"rail4_length": 2})))
    summary = run.run()
    written = json.loads((tmp_path / "out" / "cards.json").read_text())
    assert written["vertical"] == "politics" and written["cards"] == []
    assert written["refused"] == {"rail4_length": 2}
    assert written["episodes"][0]["id"] == "good-1"
    assert summary["feeds"][0] == {"id": "bad", "error": "blocked", "fetched": 0}


def test_audio_budget_skips_before_downloading(monkeypatch, tmp_path):
    def forbidden(ep):
        raise AssertionError("must not download")

    monkeypatch.setattr(run.sources, "fetch_audio", forbidden)
    record, cards, tally = run.process_episode(
        episode(seconds=4000), {"id": "x"}, [], [], run.Budget(limit=3000.0), tmp_path
    )
    assert record["status"] == "skipped_audio_budget" and cards == [] and not tally


def test_rate_limit_waits_then_succeeds(monkeypatch):
    calls = []

    def fake(ep, vocab):
        calls.append(1)
        if len(calls) == 1:
            raise asr.AsrError("429 Please try again in 30s.")
        return [TWord("ok", 0, 1)]

    slept = []
    monkeypatch.setattr(run.asr, "transcribe", fake)
    assert run.transcribe_patiently(episode(), "", sleep=slept.append)[0].text == "ok"
    assert slept == [35.0]


def test_question_line_keeps_only_the_question():
    long = ("Oui, Thierry Breton. Là, vous en faites un peu. Est-ce que vous pourriez être candidat? "
            "Est-ce que vous y pensez? Vous n'allez pas vous déclarer. Est-ce que vous pensez à la possibilité d'être")
    assert run.question_line(long) == "Est-ce que vous pourriez être candidat? Est-ce que vous y pensez?"
    assert run.question_line("de dire que vous étiez à mon profil.") == ""
    assert run.question_line("") == ""
    assert run.question_line("Will you run?") == "Will you run?"


def test_card_prints_the_tightened_question(card_world):
    row = {**CANDIDATE, "question": "Merci d'être venu. Serez-vous candidat?"}
    card, _ = run.build_card(episode(), BINDING, Candidate(**row), [], [], {}, card_world / "out")
    # Tightened to the question itself, then translated: the card prints English only.
    assert card.question == "EN Serez-vous candidat?"
    assert 'Q: "EN Serez-vous candidat?"' in card.text


def fake_voices(monkeypatch, ours):
    """Two voices in orthogonal directions; `ours` says which windows are the host's."""
    import numpy as np
    from politics import speakers

    host, guest = np.array([1.0, 0.0]), np.array([0.0, 1.0])
    monkeypatch.setattr(speakers, "_voice_profile",
                        lambda path, turns: (np.zeros(16000 * 100, dtype=np.float32), {"SPK_0": host, "SPK_1": guest}))
    monkeypatch.setattr(speakers, "_embed",
                        lambda pcm, windows: np.stack([host if ours(s) else guest for s, _ in windows]))
    return speakers


SENTENCES = [TWord("We", 0.0, 0.5), TWord("won.", 0.5, 1.2), TWord("And", 2.0, 2.5), TWord("you?", 2.5, 3.2),
             TWord("Yes.", 4.0, 4.1), TWord("Good.", 4.2, 4.3)]


def test_voice_refuses_a_sentence_in_another_voice(monkeypatch):
    speakers = fake_voices(monkeypatch, lambda start: start == 2.0)
    problem = speakers.voice_problem("a.mp3", SENTENCES, [], "SPK_1", 0.0, 3.2)
    assert problem.startswith("rail7_voice") and "And you?" in problem


def test_voice_passes_when_every_sentence_is_the_bound_speaker(monkeypatch):
    speakers = fake_voices(monkeypatch, lambda start: False)
    assert speakers.voice_problem("a.mp3", SENTENCES, [], "SPK_1", 0.0, 3.2) is None


def test_voice_measures_a_packed_short_line_with_its_neighbours(monkeypatch):
    seen = []

    def ours(start):
        seen.append(start)
        return False

    speakers = fake_voices(monkeypatch, ours)
    packed = [TWord("Yes.", 4.0, 4.1), TWord("Good.", 4.1, 4.2), TWord("Now.", 4.2, 4.3)]
    assert speakers.voice_problem("a.mp3", packed, [], "SPK_1", 4.1, 4.2) is None
    assert seen == [pytest.approx(3.65)]


def test_work_order_gives_every_feed_its_newest_first():
    a1, a2, b1, c1, c2 = (episode(id=name) for name in ("a1", "a2", "b1", "c1", "c2"))
    fa, fb, fc = {"id": "a"}, {"id": "b"}, {"id": "c"}
    order = run.work_order([(fa, [a1, a2]), (fb, [b1]), (fc, []), ({"id": "d"}, [c1, c2])])
    assert [ep.id for ep, _ in order] == ["a1", "b1", "c1", "a2", "c2"]


def test_voice_measures_a_short_line_using_the_silence_beside_it(monkeypatch):
    speakers = fake_voices(monkeypatch, lambda start: 3.0 <= start < 4.5)
    words = [TWord("We", 0.0, 0.5), TWord("won.", 0.5, 1.2), TWord("Dommage.", 3.9, 4.1), TWord("Yes", 6.0, 6.8)]
    assert "sounds like SPK_0" in speakers.voice_problem("a.mp3", words, [], "SPK_1", 0.0, 4.1)


def test_event_date_prefers_the_title_over_a_utc_upload_stamp():
    ep = episode(title="President Trump Gaggles with Press, Nov. 8, 2026", published="2026-11-09")
    assert run.event_date(ep) == "2026-11-08"
    assert run.event_date(episode(title="No date here", published="2026-11-09")) == "2026-11-09"
    far = episode(title="Looking back at Nov. 8, 2024", published="2026-11-09")
    assert run.event_date(far) == "2026-11-09"


# ---- photos across a run -----------------------------------------------------

def looks(tmp_path, name, seed):
    """A 5:7 file that no other seed resembles."""
    import numpy as np
    from PIL import Image

    path = tmp_path / f"{name}.jpg"
    block = np.random.default_rng(seed).integers(0, 255, (14, 10, 3), dtype=np.uint8)
    Image.fromarray(block, "RGB").resize((1000, 1400), Image.BICUBIC).save(path, "JPEG")
    return path


def commons(path, licence="CC BY-SA 4.0", **extra):
    return {"path": str(path), "bytes": 1, "licence": licence, "credit": f"A / {licence} / Wikimedia Commons",
            "source": f"https://commons.wikimedia.org/wiki/File:{Path(path).name}", **extra}


def flickr(path):
    return {"path": str(path), "bytes": 1, "licence": "CC BY 2.0", "credit": "A / CC BY 2.0 / Flickr",
            "source": f"https://www.flickr.com/photos/1@N00/{Path(path).stem}"}


def still(path):
    return {"path": str(path), "licence": "video still", "credit": "", "source": "https://www.youtube.com/watch?v=x&t=9s",
            "still": True}


@pytest.fixture
def sources(monkeypatch, tmp_path):
    """Each source starts empty; a test fills the ones it means to use."""
    world = {"commons": [], "stills": [], "flickr": [], "asked": []}

    def ask(which):
        def answer(*args, **kwargs):
            world["asked"].append(which)
            return world[which]

        return answer

    monkeypatch.setattr(run.photos, "photos_for", ask("commons"))
    monkeypatch.setattr(run.photos, "flickr_for", ask("flickr"))
    monkeypatch.setattr(run.PhotoPool, "_find_stills", staticmethod(ask("stills")))
    monkeypatch.setattr(run.market_data, "match_market", lambda quote, hint, markets: {})
    return world


def make_card(tmp_path, pool, start=100.5):
    row = {**CANDIDATE, "start": start}
    return run.build_card(episode(), BINDING, Candidate(**row), [], [], {}, tmp_path / "out", [Turn("SPK_2", 0, 60)], pool)


def test_two_cards_of_one_speaker_share_no_photo(sources, tmp_path):
    sources["commons"] = [commons(looks(tmp_path, f"c{i}", i)) for i in range(4)]
    pool = run.PhotoPool()
    first, _ = make_card(tmp_path, pool, 100.5)
    second, _ = make_card(tmp_path, pool, 200.5)
    assert [i["source"] for i in first.images] == [p["source"] for p in sources["commons"][:2]]
    assert [i["source"] for i in second.images] == [p["source"] for p in sources["commons"][2:]]


def test_a_copy_at_another_path_counts_as_used(sources, tmp_path):
    import shutil

    original = looks(tmp_path, "a", 1)
    copy = tmp_path / "b.jpg"
    shutil.copy(original, copy)
    other = looks(tmp_path, "c", 2)
    sources["commons"] = [commons(original), commons(copy), commons(other)]
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert [i["source"].rsplit(":", 1)[1] for i in card.images] == ["a.jpg", "c.jpg"]


def test_a_commons_copy_of_a_flickr_upload_is_the_same_photo(tmp_path):
    a = commons(looks(tmp_path, "a", 1))
    a["source"] = "https://commons.wikimedia.org/wiki/File:Dupont_(53911763900)_(cropped).jpg"
    b = flickr(looks(tmp_path, "53911763900", 2))
    assert run.same_photo(a, b)


def test_one_photographer_is_not_one_photo(tmp_path):
    a = flickr(looks(tmp_path, "111111111", 1))
    b = flickr(looks(tmp_path, "222222222", 2))
    a["source"], b["source"] = (s.replace("1@N00", "123456789@N00") for s in (a["source"], b["source"]))
    assert not run.same_photo(a, b)


def test_two_stills_of_one_video_are_not_one_photo_by_their_link(tmp_path):
    a, b = still(looks(tmp_path, "a", 1)), still(looks(tmp_path, "b", 2))
    a["source"] = b["source"] = "https://www.youtube.com/watch?v=123456789ab&t=9s"
    assert not run.same_photo(a, b)


def _with_mark(photo, mark):
    photo["dhash"] = mark
    return photo


def test_two_broadcast_stills_nine_bits_apart_are_different_moments(tmp_path):
    a = _with_mark(still(tmp_path / "a.jpg"), 0)
    b = _with_mark(still(tmp_path / "b.jpg"), (1 << 9) - 1)
    assert not run.same_photo(a, b)


def test_a_still_nine_bits_from_a_commons_photo_counts_as_that_photo(tmp_path):
    a = _with_mark(still(tmp_path / "a.jpg"), 0)
    b = _with_mark(commons(tmp_path / "b.jpg"), (1 << 9) - 1)
    assert run.same_photo(a, b)


def test_enough_commons_means_no_other_source_is_asked(sources, tmp_path):
    sources["commons"] = [commons(looks(tmp_path, "a", 1)), commons(looks(tmp_path, "b", 2))]
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert len(card.images) == 2 and sources["asked"] == ["commons"]
    assert not any(note.startswith("Photo") for note in card.notes)


def test_stills_come_before_flickr(sources, tmp_path):
    sources["commons"] = [commons(looks(tmp_path, "a", 1))]
    sources["stills"] = [still(looks(tmp_path, "s", 2))]
    sources["flickr"] = [flickr(looks(tmp_path, "f", 3))]
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert [i.get("still", False) for i in card.images] == [False, True]
    assert sources["asked"] == ["commons", "stills"]


def test_flickr_fills_in_after_the_stills(sources, tmp_path):
    sources["commons"] = [commons(looks(tmp_path, "a", 1))]
    sources["flickr"] = [flickr(looks(tmp_path, "f", 3))]
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert card.images[1]["credit"].endswith("Flickr") and sources["asked"] == ["commons", "stills", "flickr"]


def test_identity_never_rests_on_stills_while_a_verified_photo_is_left(sources, tmp_path):
    sources["stills"] = [still(looks(tmp_path, "s1", 1)), still(looks(tmp_path, "s2", 2))]
    sources["flickr"] = [flickr(looks(tmp_path, "f", 3))]
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert [i.get("still", False) for i in card.images] == [False, True]
    assert card.images[0]["credit"].endswith("Flickr")


def test_two_stills_ship_when_nothing_verified_exists(sources, tmp_path):
    sources["stills"] = [still(looks(tmp_path, "s1", 1)), still(looks(tmp_path, "s2", 2))]
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert len(card.images) == 2
    assert f"Photo 1: {run.frames.STILL_NOTE}" in card.notes and f"Photo 2: {run.frames.STILL_NOTE}" in card.notes
    assert run.ONE_PHOTO_NOTE not in card.notes


def test_a_used_up_commons_list_moves_the_next_card_to_stills(sources, tmp_path):
    sources["commons"] = [commons(looks(tmp_path, "a", 1)), commons(looks(tmp_path, "b", 2))]
    sources["stills"] = [still(looks(tmp_path, "s1", 3)), still(looks(tmp_path, "s2", 4))]
    pool = run.PhotoPool()
    make_card(tmp_path, pool, 100.5)
    second, _ = make_card(tmp_path, pool, 200.5)
    assert all(i.get("still") for i in second.images)


def test_a_photo_is_not_repeated_even_to_avoid_an_all_stills_card(sources, tmp_path):
    sources["flickr"] = [flickr(looks(tmp_path, "f", 1))]
    sources["stills"] = [still(looks(tmp_path, f"s{i}", i + 2)) for i in range(4)]
    pool = run.PhotoPool()
    first, _ = make_card(tmp_path, pool, 100.5)
    second, _ = make_card(tmp_path, pool, 200.5)
    assert any(i["credit"].endswith("Flickr") for i in first.images)
    assert all(i.get("still") for i in second.images)


def test_a_different_speaker_may_use_their_own_stock(sources, tmp_path):
    shared = commons(looks(tmp_path, "a", 1))
    sources["commons"] = [shared]
    pool = run.PhotoPool()
    assert pool.pick(episode(), BINDING)
    assert pool.pick(episode(), Binding(name="Someone Else", cluster="SPK_1", anchor="host_introduction"))
    assert pool.pick(episode(), BINDING) == []


def test_a_card_with_one_photo_ships_with_a_note(sources, tmp_path):
    sources["commons"] = [commons(looks(tmp_path, "a", 1))]
    card, held = make_card(tmp_path, run.PhotoPool())
    assert held == "" and len(card.images) == 1 and run.ONE_PHOTO_NOTE in card.notes


def test_a_card_with_no_photo_is_held(sources, tmp_path):
    card, held = make_card(tmp_path, run.PhotoPool())
    assert card is None and held == "no_photo"


def test_a_file_with_no_camera_data_gets_a_note_and_keeps_its_credit(sources, tmp_path):
    sources["commons"] = [commons(looks(tmp_path, "a", 1), no_camera=True), commons(looks(tmp_path, "b", 2))]
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert f"Photo 1: {run.NO_CAMERA_NOTE}" in card.notes
    assert not any(note.startswith("Photo 2") for note in card.notes)
    assert card.images[0]["no_camera"] is True and "no_camera" not in card.images[1]
    assert card.images[0]["licence"] == "CC BY-SA 4.0" and card.images[0]["credit"].startswith("A / CC BY-SA 4.0")


def test_a_still_is_credited_to_the_show_on_its_record(monkeypatch, tmp_path):
    made = still(looks(tmp_path, "s", 1))
    monkeypatch.setattr(run.frames, "video_for", lambda ep, name: "abcdefghijk")
    monkeypatch.setattr(run.frames, "stills_for", lambda *a, **k: [made])
    found = run.PhotoPool._find_stills(episode(), BINDING, [Turn("SPK_2", 0, 60)])
    assert found[0]["credit"] == "Video still, France Inter, L'Invité de 8h20" and found[0]["licence"] == "video still"


def test_a_feeds_own_video_is_used_with_no_measuring(monkeypatch):
    seen = {}

    def stills(video, turns, cluster, n, audio):
        seen.update(video=video, cluster=cluster, audio=audio)
        return []

    monkeypatch.setattr(run.frames, "video_for", lambda ep, name: pytest.fail("searched for a video it already had"))
    monkeypatch.setattr(run.frames, "stills_for", stills)
    run.PhotoPool._find_stills(episode(media_url=YT, audio_path="/a.mp3"), BINDING, [Turn("SPK_2", 0, 60)])
    assert seen == {"video": "JcDtAVSC7xo", "cluster": "SPK_2", "audio": None}


def test_a_podcast_is_looked_up_and_measured_against_its_audio(monkeypatch):
    seen = {}

    def stills(video, turns, cluster, n, audio):
        seen.update(video=video, audio=audio)
        return []

    monkeypatch.setattr(run.frames, "video_for", lambda ep, name: "abcdefghijk")
    monkeypatch.setattr(run.frames, "stills_for", stills)
    run.PhotoPool._find_stills(episode(audio_path="/a.mp3"), BINDING, [Turn("SPK_2", 0, 60)])
    assert seen == {"video": "abcdefghijk", "audio": "/a.mp3"}


def test_a_podcast_with_no_upload_gets_no_stills(monkeypatch):
    monkeypatch.setattr(run.frames, "video_for", lambda ep, name: "")
    monkeypatch.setattr(run.frames, "stills_for", lambda *a, **k: pytest.fail("looked for frames with no video"))
    assert run.PhotoPool._find_stills(episode(), BINDING, [Turn("SPK_2", 0, 60)]) == []


def test_a_broken_still_search_costs_only_the_stills(monkeypatch):
    def broken(ep, name):
        raise RuntimeError("yt-dlp fell over")

    monkeypatch.setattr(run.frames, "video_for", broken)
    assert run.PhotoPool._find_stills(episode(), BINDING, [Turn("SPK_2", 0, 60)]) == []


def test_a_flickr_failure_costs_only_flickr_and_logs_no_url(sources, tmp_path, monkeypatch, caplog):
    def broken(name, n=8):
        raise RuntimeError("https://api.flickr.com/services/rest/?api_key=SECRET123KEY")

    sources["commons"] = [commons(looks(tmp_path, "a", 1))]
    monkeypatch.setattr(run.photos, "flickr_for", broken)
    with caplog.at_level("INFO"):
        card, held = make_card(tmp_path, run.PhotoPool())
    assert held == "" and len(card.images) == 1 and "SECRET123KEY" not in caplog.text


def test_stills_are_found_once_per_episode(monkeypatch):
    calls = []
    monkeypatch.setattr(run.PhotoPool, "_find_stills", staticmethod(lambda *a: calls.append(a) or []))
    monkeypatch.setattr(run.photos, "photos_for", lambda name, n=8: [])
    monkeypatch.setattr(run.photos, "flickr_for", lambda name, n=8: [])
    pool = run.PhotoPool()
    pool.pick(episode(), BINDING, [Turn("SPK_2", 0, 60)])
    pool.pick(episode(), BINDING, [Turn("SPK_2", 0, 60)])
    assert len(calls) == 1


def test_the_whole_run_shares_one_pool(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "DATA", tmp_path)
    monkeypatch.setattr(run.models, "DATA", tmp_path)
    monkeypatch.setattr(run.market_data, "politics_markets", lambda *a, **k: [])
    monkeypatch.setattr(run.sources, "load_feeds", lambda: [{"id": "a"}, {"id": "b"}])
    monkeypatch.setattr(run.sources, "fetch_feed", lambda feed: [episode(id=feed["id"], feed=feed["id"])])
    pools = []

    def process(ep, feed, roster, markets, budget, out, fresh, pool, **extra):
        pools.append((pool, fresh))
        return {"id": ep.id, "status": "no_cards"}, [], Counter()

    monkeypatch.setattr(run, "process_episode", process)
    run.run(max_hours=14, fresh_select=True)
    assert len(pools) == 2 and pools[0][0] is pools[1][0]
    assert all(fresh is True for _, fresh in pools)


def test_the_flags_the_morning_run_uses():
    args = run.parse_args(["--max-hours", "14", "--fresh-select"])
    assert args.max_hours == 14.0 and args.fresh_select is True and args.feed is None
    assert run.parse_args([]).max_hours == run.MAX_AUDIO_HOURS and run.parse_args([]).fresh_select is False


def test_fourteen_hours_of_audio_fit_the_budget():
    assert run.Budget(limit=14 * 3600).fits(13.9 * 3600)
    assert not run.Budget(limit=run.MAX_AUDIO_HOURS * 3600).fits(13.9 * 3600)


def test_fresh_select_replaces_saved_proposals(monkeypatch, tmp_path):
    monkeypatch.setattr(run.models, "DATA", tmp_path)
    asked = []

    def choose(ep, words, turns, binding, markets):
        asked.append(1)
        return [Candidate(episode_id=ep.id, quote=f"Proposal {len(asked)}.")]

    monkeypatch.setattr(run.chooser, "select", choose)
    words = [TWord("Hello.", 0.0, 0.5)]
    assert run._selected(episode(), words, [], BINDING, [], False)[0].quote == "Proposal 1."
    assert run._selected(episode(), words, [], BINDING, [], False)[0].quote == "Proposal 1."
    assert run._selected(episode(), words, [], BINDING, [], True)[0].quote == "Proposal 2."
    assert run._selected(episode(), words, [], BINDING, [], False)[0].quote == "Proposal 2."
    assert len(asked) == 2


def test_a_new_transcript_never_reads_old_proposals(monkeypatch, tmp_path):
    monkeypatch.setattr(run.models, "DATA", tmp_path)
    asked = []
    monkeypatch.setattr(run.chooser, "select", lambda *a: asked.append(1) or [])
    run._selected(episode(), [TWord("Hello.", 0.0, 0.5)], [], BINDING, [], False)
    run._selected(episode(), [TWord("Other.", 0.0, 0.5)], [], BINDING, [], False)
    assert len(asked) == 2


# ---- the vetted pool -------------------------------------------------------------

CHECKED = {"mouth": "closed", "eyes": "open", "one_person": True, "sharp": True, "lit": True}


def vetted(root, speaker, rows, seed=100):
    """A pool folder in the format the lane reads: one 1000x1400 JPEG per row, then pool.json."""
    folder = Path(root) / run.pool_slug(speaker)
    folder.mkdir(parents=True, exist_ok=True)
    photos = []
    for i, row in enumerate(rows):
        row = dict(row)
        name = row.setdefault("file", f"v{i}.jpg")
        if row.pop("_make", True):
            looks(folder, Path(name).stem, seed + i)
        kind = row.setdefault("kind", "commons")
        row.setdefault("source", f"https://commons.wikimedia.org/wiki/File:{Path(name).stem}_vetted.jpg"
                       if kind != "still" else f"https://www.youtube.com/watch?v=abcdefghijk&t={i * 30}s")
        row.setdefault("licence", "CC BY-SA 4.0")
        row.setdefault("credit", f"Photographer {i} / {row['licence']} / Wikimedia Commons")
        row.setdefault("shoot", f"shoot-{i}")
        row.setdefault("date", "2025-01-20")
        row.setdefault("identity", f"File:{speaker} portrait {i}.jpg: {speaker} at the event")
        row.setdefault("episode", "wh-gaggle-1" if kind == "still" else "")
        row.setdefault("checked", dict(CHECKED))
        photos.append(row)
    (folder / "pool.json").write_text(json.dumps({"speaker": speaker, "built": "2026-11-10T04:00:00+00:00",
                                                  "photos": photos}, ensure_ascii=False), encoding="utf-8")
    return folder


def test_pool_slug_folds_to_ascii_with_hyphens():
    assert run.pool_slug("Donald Trump") == "donald-trump"
    assert run.pool_slug("Nate Silver") == "nate-silver"
    assert run.pool_slug("Jean-Noël Barrot") == "jean-noel-barrot"
    assert run.pool_slug("Dominique de Villepin") == "dominique-de-villepin"
    assert run.pool_slug("Thierry Breton") == "thierry-breton"


def test_only_free_licences_are_free():
    for good in ("Public domain", "Public domain (work of the US federal government)", "PD-USGov", "CC0",
                 "CC0 1.0", "CC BY 4.0", "CC BY-SA 2.0", "CC-BY-SA-3.0", "CC BY-SA 4.0 International",
                 "CC BY 2.0 FR", "Licence Ouverte 2.0", "Licence Ouverte / Etalab 2.0", "Licence Ouverte / Open Licence"):
        assert run.free_licence(good), good
    for bad in ("CC BY-NC 2.0", "CC BY-NC-SA 4.0", "CC BY-ND 2.0", "CC BY-NC-ND 3.0", "All rights reserved",
                "Fair use", "unknown", "", "video still", "Editorial use only", "GFDL"):
        assert not run.free_licence(bad), bad


def test_the_vetted_pool_comes_before_every_other_source(sources, tmp_path, private_data):
    sources["commons"] = [commons(looks(tmp_path, "c", 1)), commons(looks(tmp_path, "d", 2))]
    folder = vetted(private_data / "photos" / "pool", "Thierry Breton", [
        {"kind": "official", "licence": "Licence Ouverte 2.0", "shoot": "elysee-2024-09-16",
         "source": "https://www.elysee.fr/photos/breton-1", "credit": "Présidence de la République / Licence Ouverte 2.0 / elysee.fr"},
        {"kind": "commons", "shoot": "ep-2023-05-10-strasbourg"},
    ])
    card, held = make_card(tmp_path, run.PhotoPool())
    assert held == "" and sources["asked"] == []
    first, second = card.images
    assert first["source"] == "https://www.elysee.fr/photos/breton-1"
    assert first["licence"] == "Licence Ouverte 2.0" and first["credit"].startswith("Présidence de la République")
    assert first["shoot"] == "elysee-2024-09-16" and first["kind"] == "official" and first["vetted"] is True
    assert first["identity"].startswith("File:Thierry Breton portrait 0")
    assert "still" not in first and "no_camera" not in first and "episode" not in first
    assert second["shoot"] == "ep-2023-05-10-strasbourg"
    # The checked crop itself is copied, not encoded a second time.
    assert (tmp_path / "out" / first["path"]).read_bytes() == (folder / "v0.jpg").read_bytes()
    assert (tmp_path / "out" / second["path"]).read_bytes() == (folder / "v1.jpg").read_bytes()
    assert not any(note.startswith("Photo") for note in card.notes)
    assert run.ONE_PHOTO_NOTE not in card.notes


def test_vetted_rotation_never_reuses_a_file_and_spreads_the_shoots(sources, tmp_path, private_data):
    sources["commons"] = [commons(looks(tmp_path, "chain", 9))]
    vetted(private_data / "photos" / "pool", "Thierry Breton", [
        {"file": "a.jpg", "kind": "official", "shoot": "x", "licence": "Public domain"},
        {"file": "b.jpg", "kind": "commons", "shoot": "x"},
        {"file": "c.jpg", "kind": "commons", "shoot": "y"},
        {"file": "d.jpg", "kind": "still", "shoot": "z", "licence": "Public domain"},
        {"file": "e.jpg", "kind": "flickr", "shoot": "w", "licence": "CC BY 2.0",
         "source": "https://www.flickr.com/photos/someone/53911763900"},
    ])
    pool = run.PhotoPool()
    cards = [make_card(tmp_path, pool, start)[0] for start in (100.5, 200.5, 300.5)]
    files = [[Path(i["source"]).name if "commons" not in i["source"] else i["source"].rsplit(":", 1)[1]
              for i in card.images] for card in cards]
    shoots = [[i.get("shoot") for i in card.images] for card in cards]
    # Card 1 takes the first photo and the next shoot; card 2 the shoots not yet shown; card 3 what is left.
    assert shoots[0] == ["x", "y"]
    assert shoots[1] == ["w", "z"] and cards[1].images[1]["still"] is True
    assert f"Photo 2: {run.frames.STILL_NOTE}" in cards[1].notes
    assert shoots[2] == ["x", None]  # the pool ran dry: the usual chain gives the second photo
    assert files[2][1] == "chain.jpg" and sources["asked"] == ["commons"]
    every = [i["source"] for card in cards for i in card.images]
    assert len(every) == len(set(every)) == 6
    for card in cards:
        vetted_shoots = [i["shoot"] for i in card.images if i.get("vetted")]
        assert len(vetted_shoots) == len(set(vetted_shoots))
        assert not card.images[0].get("still")


def test_a_card_never_leads_with_a_pool_still_while_a_pool_photo_is_left(sources, tmp_path, private_data):
    vetted(private_data / "photos" / "pool", "Thierry Breton", [
        {"kind": "still", "shoot": "studio-2026-11-09", "licence": "Public domain"},
        {"kind": "still", "shoot": "studio-2026-11-02", "licence": "Public domain"},
        {"kind": "official", "shoot": "elysee-2024", "licence": "Licence Ouverte 2.0",
         "source": "https://www.elysee.fr/photos/1"},
    ])
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert [i.get("still", False) for i in card.images] == [False, True]
    assert card.images[0]["source"] == "https://www.elysee.fr/photos/1"
    assert card.images[1]["episode"] == "wh-gaggle-1" and card.images[1]["shoot"] == "studio-2026-11-09"
    assert f"Photo 2: {run.frames.STILL_NOTE}" in card.notes and sources["asked"] == []


def test_two_photos_of_one_shoot_never_share_a_card(sources, tmp_path, private_data):
    vetted(private_data / "photos" / "pool", "Thierry Breton", [
        {"shoot": "same-day"}, {"shoot": "same-day"},
    ])
    pool = run.PhotoPool()
    first, _ = make_card(tmp_path, pool, 100.5)
    second, _ = make_card(tmp_path, pool, 200.5)
    assert len(first.images) == 1 and run.ONE_PHOTO_NOTE in first.notes
    assert len(second.images) == 1 and first.images[0]["source"] != second.images[0]["source"]


def test_pool_stills_alone_still_get_a_verified_photo(sources, tmp_path, private_data):
    sources["commons"] = [commons(looks(tmp_path, "c", 1))]
    vetted(private_data / "photos" / "pool", "Thierry Breton", [
        {"kind": "still", "shoot": "p", "licence": "Public domain"},
        {"kind": "still", "shoot": "q", "licence": "Public domain"},
    ])
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert [i.get("still", False) for i in card.images] == [False, True]
    assert card.images[0]["source"].endswith("File:c.jpg") and card.images[1]["shoot"] == "p"


def test_a_lane_crop_of_a_vetted_commons_file_is_the_same_photo(sources, tmp_path, private_data):
    vetted(private_data / "photos" / "pool", "Thierry Breton", [
        {"source": "https://commons.wikimedia.org/wiki/File:Thierry_Breton_2023.jpg"},
    ])
    again = commons(looks(tmp_path, "lane", 50))
    again["source"] = "https://commons.wikimedia.org/wiki/File:Thierry%20Breton%202023%20(cropped).jpg"
    other = commons(looks(tmp_path, "other", 51))
    sources["commons"] = [again, other]
    card, _ = make_card(tmp_path, run.PhotoPool())
    assert [i["source"] for i in card.images] == [
        "https://commons.wikimedia.org/wiki/File:Thierry_Breton_2023.jpg", other["source"]]


def test_a_missing_pool_is_logged_and_the_usual_chain_runs(sources, tmp_path, caplog):
    sources["commons"] = [commons(looks(tmp_path, "a", 1)), commons(looks(tmp_path, "b", 2))]
    with caplog.at_level("INFO", logger="politics.run"):
        card, _ = make_card(tmp_path, run.PhotoPool())
    assert len(card.images) == 2 and sources["asked"] == ["commons"]
    assert not any(i.get("vetted") for i in card.images)
    assert "no vetted pool" in caplog.text


@pytest.mark.parametrize("payload", ["{not json", "[]", '{"speaker": "Thierry Breton"}',
                                     '{"speaker": "Thierry Breton", "photos": "x"}',
                                     '{"speaker": "Someone Else", "photos": []}'])
def test_a_malformed_pool_is_logged_and_the_usual_chain_runs(sources, tmp_path, private_data, caplog, payload):
    folder = private_data / "photos" / "pool" / "thierry-breton"
    folder.mkdir(parents=True)
    (folder / "pool.json").write_text(payload, encoding="utf-8")
    sources["commons"] = [commons(looks(tmp_path, "a", 1)), commons(looks(tmp_path, "b", 2))]
    with caplog.at_level("WARNING", logger="politics.run"):
        card, held = make_card(tmp_path, run.PhotoPool())
    assert held == "" and len(card.images) == 2 and sources["asked"] == ["commons"]
    assert "vetted pool" in caplog.text


def test_a_bad_pool_row_costs_only_that_row(sources, tmp_path, private_data, caplog):
    from PIL import Image

    root = private_data / "photos" / "pool"
    folder = vetted(root, "Thierry Breton", [
        {"file": "nc.jpg", "licence": "CC BY-NC 2.0"},
        {"file": "open.jpg", "checked": {**CHECKED, "mouth": "open"}},
        {"file": "blink.jpg", "checked": {**CHECKED, "eyes": "closed"}},
        {"file": "two.jpg", "checked": {**CHECKED, "one_person": False}},
        {"file": "small.jpg", "_make": False},
        {"file": "../escape.jpg", "_make": False},
        {"file": "nobody.jpg", "identity": ""},
        {"file": "missing.jpg", "_make": False},
        {"file": "odd.jpg", "kind": "screenshot"},
        {"file": "good.jpg", "shoot": "fine"},
    ])
    Image.new("RGB", (800, 1120), (90, 90, 90)).save(folder / "small.jpg", "JPEG")
    with caplog.at_level("WARNING", logger="politics.run"):
        kept = run.load_vetted(root, "Thierry Breton")
    assert [Path(photo["path"]).name for photo in kept] == ["good.jpg"]
    assert caplog.text.count("left out") == 9
    assert "not a free licence" in caplog.text and "checked.mouth" in caplog.text


# ---- no silent drops -------------------------------------------------------------

LONG = ("Nous allons agir, et nous allons agir vite, parce que les Européens attendent une réponse claire "
        "sur la défense, sur l'énergie et sur la compétitivité de notre industrie face à la Chine.")


@pytest.fixture
def episode_world(monkeypatch, private_data):
    """process_episode with every outside step replaced: what reaches the loop is what the test says."""
    world = {"fetched": [], "transcribed": []}

    def fetch(ep):
        world["fetched"].append(ep.id)
        ep.seconds, ep.audio_path = 1301, "/a.mp3"

    def transcribe(ep, vocab=""):
        world["transcribed"].append(ep.id)
        return [TWord("Bonjour.", 0.0, 0.5)]

    monkeypatch.setattr(run.sources, "fetch_audio", fetch)
    monkeypatch.setattr(run.asr, "will_call", lambda ep, backend: False)
    monkeypatch.setattr(run.asr, "transcribe", transcribe)
    monkeypatch.setattr(run.speakers, "diarize", lambda path, words: [Turn("SPK_2", 0, 600)])
    monkeypatch.setattr(run.speakers, "bind_all", lambda *a: [BINDING])
    monkeypatch.setattr(run.rails, "binding_problem", lambda binding: None)
    monkeypatch.setattr(run.speakers, "voice_problem", lambda *a: "")
    monkeypatch.setattr(run.market_data, "match_market", lambda quote, hint, markets: {})
    return world


def test_every_quote_refused_after_selection_is_written_out_in_full(episode_world, sources, tmp_path, monkeypatch):
    rows = [
        {**CANDIDATE, "quote": LONG, "start": 100.5, "end": 112.0},               # gets the one photo
        {**CANDIDATE, "quote": "Trop long.", "start": 200.5, "end": 260.0},        # a rail
        {**CANDIDATE, "quote": "Ça casse.", "start": 300.5, "end": 303.0},         # the rails crash
        {**CANDIDATE, "quote": "Polymarket le dit.", "start": 400.5, "end": 403.0},
        {**CANDIDATE, "quote": LONG + " Encore.", "start": 500.5, "end": 513.0},  # no photo left
        {**CANDIDATE, "quote": "Déjà refusé.", "start": 600.5, "end": 602.0, "refused": "select_subject: none"},
    ]
    monkeypatch.setattr(run, "_selected", lambda *a: [Candidate(**row) for row in rows])

    def rails_of(candidate, *a):
        if candidate.quote == "Trop long.":
            candidate.refused = "rail4_length: 61 words, over the cap"
        if candidate.quote == "Ça casse.":
            raise ValueError("broken")

    monkeypatch.setattr(run.rails, "apply_rails", rails_of)
    sources["commons"] = [commons(looks(tmp_path, "a", 1))]
    held = []
    record, cards, tally = run.process_episode(episode(), {"id": "x"}, [], [], run.Budget(limit=1e6), tmp_path / "out",
                                               held=held)
    assert [card.quote for card in cards] == [LONG]
    assert [row["rail"] for row in held] == ["rail4_length", "rail_error", "card_polymarket_mention", "no_photo",
                                             "select_subject"]
    assert len(held) == sum(tally.values()) and record["proposals"] == len(cards) + len(held)
    no_photo = held[3]
    assert no_photo["quote"] == LONG + " Encore." and len(no_photo["quote"]) > 160
    assert no_photo == {
        "speaker": "Thierry Breton", "episode_id": "france-inter-8h20-abc", "show": "France Inter, L'Invité de 8h20",
        "episode_title": "Thierry Breton : la confiance", "date": "2026-11-09", "lang": "fr",
        "start": 500.5, "end": 513.0, "link": "https://cdn.example.test/a.mp3?x=1#t=498",
        "quote": LONG + " Encore.", "translation": "We will act.", "question": "Vraiment ?", "subject": "on Europe",
        "why": "Stakes.", "notes": [], "rail": "no_photo", "reason": "no_photo",
    }
    assert held[0]["reason"] == "rail4_length: 61 words, over the cap"
    assert held[1]["reason"] == "rail_error: could not check (ValueError)"


def test_the_run_writes_held_quotes_beside_the_counts(monkeypatch, tmp_path, private_data):
    monkeypatch.setattr(run.market_data, "politics_markets", lambda *a, **k: [])
    monkeypatch.setattr(run.sources, "load_feeds", lambda: [{"id": "a"}])
    monkeypatch.setattr(run.sources, "fetch_feed", lambda feed: [episode(id="a-1", feed="a")])

    def process(ep, feed, roster, markets, budget, out, fresh, pool, cached_only=False, held=None):
        held.append(run.held_quote(ep, BINDING, Candidate(**{**CANDIDATE, "quote": LONG}), "no_photo"))
        return {"id": ep.id, "status": "no_cards"}, [], Counter({"no_photo": 1})

    monkeypatch.setattr(run, "process_episode", process)
    summary = run.run()
    written = json.loads((private_data / "out" / "held-quotes.json").read_text(encoding="utf-8"))
    assert written["refused"] == {"no_photo": 1} and written["count"] == 1
    assert written["held"][0]["n"] == 1 and written["held"][0]["quote"] == LONG
    assert written["held"][0]["episode_id"] == "a-1"
    assert summary["held_quotes"] == 1
    assert json.loads((private_data / "out" / "cards.json").read_text())["refused"] == {"no_photo": 1}


# ---- cached-only and --out ---------------------------------------------------------

def cached_transcript(ep, words, backend="whisper-1"):
    path = asr.transcript_path(ep)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "episode_id": ep.id, "backend": backend, "model": backend, "lang": ep.lang, "vocab": "",
        "prompt_sent": True, "prompt_style": 2, "parts": 1,
        "words": [{"text": w.text, "start": w.start, "end": w.end} for w in words],
        "segments": [{"start": 0.0, "end": 10.0, "text": " ".join(w.text for w in words)}], "seams": [],
    }), encoding="utf-8")


@pytest.fixture
def no_transcriber(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("the transcriber was called")

    monkeypatch.setattr(run.asr, "_client", refuse)
    monkeypatch.setattr(run.asr, "_call", refuse)


def test_cached_only_skips_an_untranscribed_episode_before_its_audio(monkeypatch, tmp_path, no_transcriber):
    monkeypatch.setattr(run.sources, "fetch_audio", lambda ep: pytest.fail("fetched audio for an uncached episode"))
    record, cards, tally = run.process_episode(episode(), {"id": "x"}, [], [], run.Budget(limit=1e6), tmp_path,
                                               cached_only=True)
    assert record["status"] == "skipped_not_cached" and "whisper-1" in record["reason"]
    assert cards == [] and not tally


def test_cached_only_skips_a_transcript_from_another_backend(monkeypatch, tmp_path, no_transcriber):
    ep = episode()
    cached_transcript(ep, [TWord("Bonjour.", 0.0, 0.5)], backend="groq")
    monkeypatch.setattr(run.sources, "fetch_audio", lambda ep: pytest.fail("fetched audio for an uncached episode"))
    record, _, _ = run.process_episode(ep, {"id": "x"}, [], [], run.Budget(limit=1e6), tmp_path, cached_only=True)
    assert record["status"] == "skipped_not_cached"


def test_cached_only_reads_the_saved_transcript_and_saved_proposals(monkeypatch, tmp_path, no_transcriber, sources):
    ep = episode()
    words = [TWord("Nous", 100.5, 100.8), TWord("allons", 100.8, 101.2), TWord("agir.", 101.2, 103.0)]
    cached_transcript(ep, words)

    def fetch(ep):
        ep.seconds, ep.audio_path = 1301, "/a.mp3"

    monkeypatch.setattr(run.sources, "fetch_audio", fetch)
    monkeypatch.setattr(run.speakers, "diarize", lambda path, words: [Turn("SPK_2", 0, 600)])
    monkeypatch.setattr(run.speakers, "bind_all", lambda *a: [BINDING])
    monkeypatch.setattr(run.rails, "binding_problem", lambda binding: None)
    monkeypatch.setattr(run.rails, "apply_rails", lambda *a: None)
    monkeypatch.setattr(run.speakers, "voice_problem", lambda *a: "")
    monkeypatch.setattr(run.chooser, "select", lambda *a: pytest.fail("asked the quote model again"))
    saved = run.proposals_path(ep, asr._cached_words(json.loads(asr.transcript_path(ep).read_text())), BINDING)
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps([CANDIDATE]), encoding="utf-8")
    sources["commons"] = [commons(looks(tmp_path, "a", 1)), commons(looks(tmp_path, "b", 2))]
    budget = run.Budget(limit=1e6)
    record, cards, _ = run.process_episode(ep, {"id": "x"}, [], [], budget, tmp_path / "rerun", cached_only=True)
    assert record["status"] == "cards" and record["words"] == 3 and record["proposals_saved"] is True
    assert [card.quote for card in cards] == ["Nous allons agir."]
    assert budget.fresh == 0 and (tmp_path / "rerun" / cards[0].images[0]["path"]).exists()


def test_a_cached_only_run_writes_only_into_its_own_out_folder(monkeypatch, tmp_path, private_data):
    monkeypatch.setattr(run.market_data, "politics_markets", lambda *a, **k: [])
    monkeypatch.setattr(run.sources, "load_feeds", lambda: [{"id": "a"}])
    fetched = []
    monkeypatch.setattr(run.sources, "fetch_feed", lambda feed: fetched.append(feed["id"]) or [episode(id="a-1", feed="a")])
    seen = {}

    def process(ep, feed, roster, markets, budget, out, fresh, pool, cached_only=False, held=None):
        seen.update(out=out, fresh=fresh, cached_only=cached_only)
        return {"id": ep.id, "status": "skipped_not_cached"}, [], Counter()

    monkeypatch.setattr(run, "process_episode", process)
    rerun = tmp_path / "rerun"
    summary = run.run(max_hours=14, cached_only=True, out_dir=rerun)
    assert fetched == ["a"] and seen == {"out": rerun, "fresh": False, "cached_only": True}
    assert {p.name for p in rerun.iterdir()} >= {"cards.json", "held-quotes.json", "run.json"}
    assert not (private_data / "out").exists()
    assert summary["cached_only"] is True and summary["out"] == str(rerun)
    assert json.loads((rerun / "run.json").read_text())["cached_only"] is True


def test_the_flags_a_cached_rerun_uses():
    args = run.parse_args(["--max-hours", "14", "--cached-only", "--out", "/tmp/politics-rerun"])
    assert args.cached_only is True and args.out == Path("/tmp/politics-rerun") and args.fresh_select is False
    defaults = run.parse_args([])
    assert defaults.cached_only is False and defaults.out is None
    with pytest.raises(SystemExit):
        run.parse_args(["--cached-only", "--fresh-select"])


def test_flag_card_redoes_flags_and_never_the_words():
    roster = [{"name": "Donald Trump", "aliases": [], "flag": "🇺🇸", "verified": True, "office": "President of the United States"},
              {"name": "Vladimir Putin", "aliases": [], "flag": "🇷🇺", "verified": True, "office": ""}]
    card = {"speaker": "Donald Trump", "subject": "on Putin", "question": "", "english": ["Putin called me. It went well."],
            "quote": "Putin called me. It went well.", "show": "White House", "date": "2026-11-09", "lang": "en",
            "notes": ["No flag for Donald Trump: old", "Why: stakes"], "text": "old"}
    out = run.flag_card(card, roster)
    assert out["text"] == '🎙️ Donald Trump 🇺🇸 on Putin 🇷🇺:\n\n"Putin 🇷🇺 called me.\n\nIt went well."\n\n[White House, Nov 9]'
    assert out["notes"] == ["Why: stakes"] and out["office"] == "President of the United States"
    assert out["english"] == card["english"]


# ---- one binding per segment ----------------------------------------------------------

FIRST = Binding(name="Thierry Breton", cluster="SPK_2", anchor="host_introduction", share=0.7, start=10.0, end=300.0,
                evidence='SPK_0 at 10.0s: "Bonjour Thierry Breton"; first reply by SPK_2 at 14.0s: "Bonjour"')
SECOND = Binding(name="Marine Dupont", cluster="SPK_3", anchor="host_introduction", share=0.7, start=300.0, end=600.0,
                 evidence='SPK_0 at 300.0s: "Notre invitée Marine Dupont"; first reply by SPK_3 at 305.0s: "Merci"')
PANEL = Binding(refusal="segment 600-900s: a panel starts at 600.0s", start=600.0, end=900.0)


def segments_world(monkeypatch, tmp_path, sources, selected):
    monkeypatch.setattr(run.speakers, "bind_all", lambda *a: [FIRST, SECOND, PANEL])
    monkeypatch.setattr(run.rails, "binding_problem", lambda b: f"rail8_binding: {b.refusal}" if b.refusal else None)
    monkeypatch.setattr(run, "_selected", selected)
    monkeypatch.setattr(run.rails, "apply_rails", lambda *a: None)
    sources["commons"] = [commons(looks(tmp_path, f"c{i}", i)) for i in range(4)]
    return run.process_episode(episode(), {"id": "x"}, [], [], run.Budget(limit=1e6), tmp_path / "out")


def test_every_bound_segment_gets_its_own_selection_and_cards(episode_world, sources, tmp_path, monkeypatch):
    seen = []

    def selected(ep, words, turns, binding, markets, fresh):
        seen.append(binding)
        start = 100.5 if binding is FIRST else 400.5
        return [Candidate(**{**CANDIDATE, "quote": LONG, "start": start, "end": start + 11.5})]

    record, cards, _ = segments_world(monkeypatch, tmp_path, sources, selected)
    assert seen == [FIRST, SECOND]
    assert [(c.speaker, c.anchor_evidence) for c in cards] == [("Thierry Breton", FIRST.evidence), ("Marine Dupont", SECOND.evidence)]
    assert record["status"] == "cards" and len(record["bindings"]) == 3
    assert [(s["name"], s["start"], s["end"], s["cards"]) for s in record["segments"]] == [
        ("Thierry Breton", 10.0, 300.0, 1), ("Marine Dupont", 300.0, 600.0, 1)]


def test_a_segment_whose_selection_fails_costs_only_itself_and_still_marks_the_episode(
    episode_world, sources, tmp_path, monkeypatch
):
    def selected(ep, words, turns, binding, markets, fresh):
        if binding is FIRST:
            raise RuntimeError("the quote model fell over")
        return [Candidate(**{**CANDIDATE, "quote": LONG, "start": 400.5, "end": 412.0})]

    record, cards, _ = segments_world(monkeypatch, tmp_path, sources, selected)
    assert [c.speaker for c in cards] == ["Marine Dupont"]
    assert record["status"] == "select_failed" and "Thierry Breton 10-300s" in record["reason"]
    assert [s["status"] for s in record["segments"]] == ["select_failed", "cards"]


def test_an_episode_where_every_segment_is_refused_says_why(episode_world, tmp_path, monkeypatch):
    monkeypatch.setattr(run.speakers, "bind_all", lambda *a: [PANEL, Binding(refusal="segment 900-990s: a teaser")])
    monkeypatch.setattr(run.rails, "binding_problem", lambda b: f"rail8_binding: {b.refusal}" if b.refusal else None)
    record, cards, _ = run.process_episode(episode(), {"id": "x"}, [], [], run.Budget(limit=1e6), tmp_path / "out")
    assert record["status"] == "unbound" and cards == []
    assert "a panel starts at 600.0s" in record["reason"] and "a teaser" in record["reason"]


def test_the_proposals_cache_keys_on_the_window_and_keeps_the_old_key_for_a_whole_episode(monkeypatch, tmp_path):
    import hashlib
    import os

    monkeypatch.setattr(run.models, "DATA", tmp_path)
    words = [TWord("Hello.", 0.0, 0.5)]
    legacy = hashlib.sha256(json.dumps(
        [BINDING.name, BINDING.cluster, os.environ.get("OPENAI_QUOTE_MODEL", ""), run.chooser.PROMPT_VERSION,
         [[w.text, w.start] for w in words]], ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    assert run.proposals_path(episode(), words, BINDING).name == f"{episode().id}.{legacy}.json"
    one_voice_two_windows = [Binding(**{**BINDING.__dict__, "start": a, "end": b}) for a, b in ((10.0, 300.0), (300.0, 600.0))]
    paths = {run.proposals_path(episode(), words, b) for b in [BINDING, *one_voice_two_windows]}
    assert len(paths) == 3


def test_stills_are_found_per_binding_and_only_from_its_window(monkeypatch):
    seen = []

    def stills(video, turns, cluster, n, audio):
        seen.append((cluster, [(t.start, t.end) for t in turns]))
        return []

    monkeypatch.setattr(run.frames, "stills_for", stills)
    monkeypatch.setattr(run.photos, "photos_for", lambda name, n=8: [])
    monkeypatch.setattr(run.photos, "flickr_for", lambda name, n=8: [])
    turns = [Turn("SPK_2", 20, 200), Turn("SPK_3", 320, 500), Turn("SPK_2", 650, 700)]
    pool = run.PhotoPool()
    pool.pick(episode(media_url=YT), FIRST, turns)
    pool.pick(episode(media_url=YT), SECOND, turns)
    pool.pick(episode(media_url=YT), SECOND, turns)
    assert seen == [("SPK_2", [(20, 200)]), ("SPK_3", [(320, 500)])]


def test_a_vetted_still_from_the_speakers_own_video_is_allowed(tmp_path):
    from PIL import Image
    Image.new("RGB", (1000, 1400), (9, 9, 9)).save(tmp_path / "s.jpg", "JPEG")
    entry = {"file": "s.jpg", "kind": "still", "source": "https://www.youtube.com/watch?v=abc&t=12",
             "licence": "Video still", "credit": "Video still, Still Counting / YouTube", "identity": "his own channel",
             "shoot": "", "date": "", "episode": "x",
             "checked": {"mouth": "closed", "eyes": "open", "one_person": True, "sharp": True, "lit": True}}
    assert run.vetted_problem(entry, tmp_path) == ""
    assert "not a free licence" in run.vetted_problem({**entry, "kind": "flickr"}, tmp_path)
    assert "not a free licence" in run.vetted_problem({**entry, "source": "https://example.com/x"}, tmp_path)


def test_avoid_counts_earlier_cards_photos_as_used(tmp_path):
    from PIL import Image
    (tmp_path / "img").mkdir()
    Image.new("RGB", (1000, 1400), (40, 40, 40)).save(tmp_path / "img" / "a.jpg", "JPEG")
    cards = {"cards": [{"speaker": "Ted Cruz", "images": [{"path": "img/a.jpg", "source": "https://x/1"},
                                                          {"path": "img/missing.jpg", "source": "https://x/2"}]}]}
    (tmp_path / "cards.json").write_text(json.dumps(cards))
    pool = run.PhotoPool(tmp_path / "pool")
    assert pool.avoid(tmp_path / "cards.json") == 1
    assert pool._used["Ted Cruz"][0]["source"] == "https://x/1"


def test_georges_parsi_card_layout():
    run_text = ("But if anything, this will lead to a scenario in which the Israelis will push much more aggressively in the "
                "next couple of weeks for a restart of the war, because they will recognize that by the time the Democrats "
                "take over Congress, or potentially even before on December 10th, when they have to renew the budgets, if "
                "they haven't gotten that escalation by then, it probably will not happen.")
    text = run.card_text("Trita Parsi", "pressure to restart the war", "", [run_text], "Piers Morgan Uncensored", "2026-11-05")
    assert text.split("\n\n")[1:3] == [
        '"This will lead to a scenario in which the Israelis will push much more aggressively in the next couple of weeks for a restart of the war',
        "Because they will recognize that by the time the Democrats take over Congress, or potentially even before on "
        "December 10th, when they have to renew the budgets, if they haven't gotten that escalation by then, it probably will not happen.\"",
    ]


def test_short_sentences_and_short_cards_are_left_alone():
    assert run.break_long("We will win, because we are better.") == ["We will win, because we are better."]
    assert run.trim_lead("So we won the vote.") == "We won the vote."
    assert run.trim_lead("So we won.") == "So we won."
    assert run.trim_lead("And yes.") == "And yes."


def test_a_podcast_card_links_to_its_lined_up_video(monkeypatch, tmp_path):
    import numpy as np
    audio = tmp_path / "a.mp3"; audio.write_bytes(b"x")
    ep = episode(audio_path=str(audio))
    monkeypatch.setattr(run.frames, "video_for", lambda e, name: "abcdefghijk")
    monkeypatch.setattr(run.frames, "_video_audio", lambda v: tmp_path / "v.m4a")
    monkeypatch.setattr(run, "_envelope_of", lambda path: np.zeros(10))
    monkeypatch.setattr(run.frames, "window_offset", lambda a, v, s, e: 30.0)
    link, note = run.visual_link(ep, "Thierry Breton", 100.0, 110.0)
    assert link == "https://www.youtube.com/watch?v=abcdefghijk&t=128s" and "lined up" in note


def test_a_podcast_with_no_video_gets_no_link(monkeypatch, tmp_path):
    audio = tmp_path / "a.mp3"; audio.write_bytes(b"x")
    monkeypatch.setattr(run.frames, "video_for", lambda e, name: "")
    monkeypatch.setattr(run, "_video_candidates", lambda e, name: [])
    link, why = run.visual_link(episode(audio_path=str(audio)), "Thierry Breton", 100.0, 110.0)
    assert link == "" and "no YouTube upload" in why


def test_a_clip_that_does_not_line_up_is_never_linked(monkeypatch, tmp_path):
    import numpy as np
    audio = tmp_path / "a.mp3"; audio.write_bytes(b"x")
    monkeypatch.setattr(run.frames, "video_for", lambda e, name: "")
    monkeypatch.setattr(run, "_video_candidates", lambda e, name: ["clip1", "clip2"])
    monkeypatch.setattr(run.frames, "_video_audio", lambda v: tmp_path / f"{v}.m4a")
    monkeypatch.setattr(run, "_envelope_of", lambda path: np.zeros(10))
    monkeypatch.setattr(run.frames, "window_offset", lambda a, v, s, e: None)
    link, why = run.visual_link(episode(audio_path=str(audio)), "Thierry Breton", 100.0, 110.0)
    assert link == "" and "lined up" in why


def test_build_card_holds_a_card_nobody_can_watch(card_world, monkeypatch):
    monkeypatch.setenv("POLITICS_REQUIRE_VIDEO", "1")
    monkeypatch.setattr(run.frames, "video_for", lambda e, name: "")
    monkeypatch.setattr(run, "_video_candidates", lambda e, name: [])
    card, held = run.build_card(episode(), BINDING, Candidate(**CANDIDATE), [], [], {}, card_world / "out")
    assert card is None and held.startswith("no_visual_source")
