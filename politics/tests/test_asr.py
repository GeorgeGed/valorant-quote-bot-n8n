"""The speech APIs are faked. One test runs the real OpenAI SDK against a fake
HTTP transport, so the wire format of both backends is checked without a key."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.append(str(Path(__file__).resolve().parents[2] / "worker"))

from matching import Word, find_quote  # noqa: E402
from politics import asr, models, sources  # noqa: E402
from politics.models import Episode, TWord  # noqa: E402
from politics.sources import AudioPart  # noqa: E402


def response(text="Hello there. We won big.", step=0.5, start=0.0):
    """A verbose_json body: bare words, punctuation only in the segment text."""
    tokens = text.split()
    words = [
        {"word": t.strip(".,?!").lower(), "start": start + i * step, "end": start + (i + 1) * step}
        for i, t in enumerate(tokens)
    ]
    return {
        "text": text,
        "words": words,
        "segments": [{
            "id": 0, "seek": 0, "start": start, "end": start + len(tokens) * step, "text": f" {text}",
            "avg_logprob": -0.2, "no_speech_prob": 0.01, "compression_ratio": 1.3, "tokens": [1, 2],
        }],
    }


class FakeClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append({**kwargs, "file": kwargs["file"].name})
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def ep():
    return Episode(id="show-0123456789", feed="show", show="S", title="T", published="2026-11-09",
                   lang="en", page_url="https://show.example", media_url="https://cdn.example/a.mp3")


@pytest.fixture
def setup(monkeypatch, tmp_path, ep):
    """Fake audio on disk and a fake API client. Returns a function to arm them."""
    monkeypatch.setattr(models, "DATA", tmp_path / "data")
    monkeypatch.delenv("POLITICS_ASR", raising=False)
    (tmp_path / "a.mp3").write_bytes(b"fake")

    def arm(*responses, parts=None):
        chosen = parts or [AudioPart(tmp_path / "a.mp3", 0.0, 100.0)]
        for part in chosen:
            part.path.write_bytes(b"fake")
        monkeypatch.setattr(sources, "audio_parts", lambda episode: chosen)
        client = FakeClient(*responses)
        monkeypatch.setattr(asr, "_client", lambda config: client)
        return client

    return arm


def test_whisper_call_shape(setup, ep):
    client = setup(response())
    asr.transcribe(ep, vocab="Macron, Bardella")
    call = client.calls[0]
    assert call["model"] == "whisper-1"
    assert call["response_format"] == "verbose_json"
    assert call["timestamp_granularities"] == ["word", "segment"]
    assert call["language"] == "en"
    assert call["prompt"] == "Macron, Bardella."
    assert call["file"].endswith("a.mp3")


def test_words_come_back_timed_and_punctuated(setup, ep):
    setup(response())
    words = asr.transcribe(ep)
    assert all(isinstance(w, TWord) for w in words)
    assert [w.text for w in words] == ["Hello", "there.", "We", "won", "big."]
    assert (words[0].start, words[0].end) == (0.0, 0.5)


def test_a_quote_is_findable_in_the_result(setup, ep):
    setup(response())
    timed = [Word(w.text, w.start, w.end) for w in asr.transcribe(ep)]
    match = find_quote("We won big", timed)
    assert match is not None
    assert match.verbatim_quote == "We won big."
    assert (match.start_seconds, match.end_seconds) == (1.0, 2.5)


def test_french_mark_attached_when_words_exclude_it(setup, ep):
    ep.lang = "fr"
    body = {
        "words": [
            {"word": "Pourquoi", "start": 0.0, "end": 0.5},
            {"word": "parce", "start": 1.0, "end": 1.2},
            {"word": "que", "start": 1.2, "end": 1.4},
        ],
        "segments": [{"start": 0.0, "end": 1.4, "text": " Pourquoi ? Parce que."}],
    }
    setup(body)
    assert [w.text for w in asr.transcribe(ep)] == ["Pourquoi?", "Parce", "que."]


# --- French elisions: what whisper-1 really returns ---------------------------


def french(segments, step=0.3):
    """Segment texts, with word arrays split at every apostrophe and hyphen as whisper-1 does."""
    words, out, at = [], [], 0.0
    for text in segments:
        start = at
        for token in text.replace("'", " ").replace("-", " ").split():
            bare = token.strip(".,?!;:")
            if bare:
                words.append({"word": bare, "start": round(at, 3), "end": round(at + step, 3)})
                at += step
        out.append({"start": round(start, 3), "end": round(at, 3), "text": f" {text}"})
        at += 0.5
    return {"words": words, "segments": out}


def test_elisions_read_as_the_segment_writes_them(setup, ep):
    ep.lang = "fr"
    setup(french(["Je pense qu'il faut d'abord envoyer l'armée."]))
    assert [w.text for w in asr.transcribe(ep)] == ["Je", "pense", "qu'il", "faut", "d'abord", "envoyer", "l'armée."]


def test_a_sentence_ending_on_an_elision_keeps_its_full_stop(setup, ep):
    ep.lang = "fr"
    setup(french(["Nous sommes en guerre aujourd'hui.", "Vous avez choisi d'envoyer?"]))
    words = asr.transcribe(ep)
    assert [w.text for w in words[-5:]] == ["aujourd'hui.", "Vous", "avez", "choisi", "d'envoyer?"]


def test_a_french_spaced_question_mark_lands_on_the_elision(setup, ep):
    ep.lang = "fr"
    setup(french(["Comment arrivez-vous à l'Élysée ?"]))
    assert asr.transcribe(ep)[-1].text == "l'Élysée?"


def test_the_joined_word_spans_its_parts(setup, ep):
    ep.lang = "fr"
    setup(french(["Il dit qu'il part."], step=0.5))
    joined = asr.transcribe(ep)[2]
    assert (joined.text, joined.start, joined.end) == ("qu'il", 1.0, 2.0)


def test_timestamps_stay_in_order_and_valid(setup, ep):
    ep.lang = "fr"
    setup(french(["C'est ce qu'il a dit, c'est-à-dire qu'on ne l'a pas vu aujourd'hui."]))
    words = asr.transcribe(ep)
    assert all(w.end >= w.start for w in words)
    assert all(a.end <= b.start + 1e-6 for a, b in zip(words, words[1:]))


def test_capitals_and_compounds_come_from_the_segment(setup, ep):
    ep.lang = "fr"
    setup(french(["Qu'est-ce qui les anime? C'est-à-dire la France."]))
    assert [w.text for w in asr.transcribe(ep)] == ["Qu'est-ce", "qui", "les", "anime?", "C'est-à-dire", "la", "France."]


def test_the_same_elision_twice_joins_both_in_order(setup, ep):
    ep.lang = "fr"
    setup(french(["Je crois qu'il part et qu'il revient."]))
    assert [w.text for w in asr.transcribe(ep)].count("qu'il") == 2


def test_only_what_the_segment_joins_is_joined(setup, ep):
    """"M. Macron" has no apostrophe in the text, so its two words stay two words."""
    ep.lang = "fr"
    setup({
        "words": [{"word": w, "start": i * 0.4, "end": (i + 1) * 0.4} for i, w in enumerate(["M", "Macron", "part"])],
        "segments": [{"start": 0.0, "end": 1.2, "text": " M. Macron part."}],
    })
    assert [w.text for w in asr.transcribe(ep)] == ["M.", "Macron", "part."]


def test_words_the_segment_does_not_spell_are_left_alone(setup, ep):
    """The two streams disagree: nothing is invented to make them agree."""
    ep.lang = "fr"
    setup({
        "words": [{"word": w, "start": i * 0.4, "end": (i + 1) * 0.4} for i, w in enumerate(["il", "dit", "qu", "elle", "part"])],
        "segments": [{"start": 0.0, "end": 2.0, "text": " Il dit qu'il part."}],
    })
    assert [w.text for w in asr.transcribe(ep)] == ["Il", "dit", "qu", "elle", "part."]


def test_a_french_quote_with_elisions_is_findable_verbatim(setup, ep):
    ep.lang = "fr"
    setup(french(["Il faut que l'Europe s'unisse aujourd'hui."]))
    timed = [Word(w.text, w.start, w.end) for w in asr.transcribe(ep)]
    match = find_quote("Il faut que l'Europe s'unisse aujourd'hui.", timed)
    assert match is not None and match.verbatim_quote == "Il faut que l'Europe s'unisse aujourd'hui."
    assert (match.start_seconds, match.end_seconds) == (timed[0].start, timed[-1].end)


def test_the_rails_read_a_joined_quote_back_exactly(setup, ep):
    from politics.models import Candidate
    from politics.rails import _locate

    ep.lang = "fr"
    setup(french(["Je pense qu'il faut d'abord envoyer l'armée aujourd'hui."]))
    words = asr.transcribe(ep)
    quote = "Je pense qu'il faut d'abord envoyer l'armée aujourd'hui."
    assert _locate(Candidate(ep.id, quote, start=words[0].start, end=words[-1].end), words) == (0, len(words) - 1)


def test_elisions_are_rejoined_across_part_offsets(setup, ep, tmp_path):
    ep.lang = "fr"
    setup(french(["Il dit qu'il part aujourd'hui."]), parts=[AudioPart(tmp_path / "p.mp3", 50.0, 100.0)])
    words = asr.transcribe(ep)
    assert words[2].text == "qu'il" and words[2].start == 50.6 and words[-1].text == "aujourd'hui."


def test_english_is_never_rejoined(setup, ep):
    setup({
        "words": [{"word": w, "start": i * 0.4, "end": (i + 1) * 0.4} for i, w in enumerate(["we", "don", "t", "know"])],
        "segments": [{"start": 0.0, "end": 1.6, "text": " We don't know."}],
    })
    assert len(asr.transcribe(ep)) == 4


def test_hyphenated_compounds_read_as_the_segment_writes_them(setup, ep):
    """Measured on a real France Inter transcript: "peut-être" and "Est-ce" came back split."""
    ep.lang = "fr"
    setup(french(["Est-ce que vous êtes peut-être parti aux États-Unis?"]))
    assert [w.text for w in asr.transcribe(ep)] == [
        "Est-ce", "que", "vous", "êtes", "peut-être", "parti", "aux", "États-Unis?"
    ]


def test_a_quote_with_a_hyphenated_compound_is_read_back_exactly(setup, ep):
    from politics.models import Candidate
    from politics.rails import _locate

    ep.lang = "fr"
    setup(french(["Ce qui risque de se passer peut-être dans certains pays baltes, dont la Lettonie."]))
    words = asr.transcribe(ep)
    quote = "Ce qui risque de se passer peut-être dans certains pays baltes, dont la Lettonie."
    assert _locate(Candidate(ep.id, quote, start=words[0].start, end=words[-1].end), words) == (0, len(words) - 1)


def test_english_hyphens_are_never_joined(setup, ep):
    setup({
        "words": [{"word": w, "start": i * 0.4, "end": (i + 1) * 0.4} for i, w in enumerate(["a", "long", "term", "plan"])],
        "segments": [{"start": 0.0, "end": 1.6, "text": " A long-term plan."}],
    })
    assert len(asr.transcribe(ep)) == 4


def test_a_french_transcript_stored_before_the_hyphen_rule_reads_back_joined(setup, ep):
    """No second paid call: the stored words are joined again on the way out."""
    ep.lang = "fr"
    client = setup()
    body = french(["Il est peut-être parti."])
    stored = {
        "episode_id": ep.id, "backend": "whisper-1", "model": "whisper-1", "lang": "fr",
        "words": [{"text": w["word"], "start": w["start"], "end": w["end"]} for w in body["words"]],
        "segments": body["segments"], "seams": [],
    }
    path = asr.transcript_path(ep)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(stored), encoding="utf-8")
    assert [w.text for w in asr.transcribe(ep)] == ["Il", "est", "peut-être", "parti"]
    assert client.calls == []


def _long_text(sentences: int, words_each: int) -> str:
    body = " ".join(f"mot{i}" for i in range(words_each - 1))
    return " ".join(f"Debut {body}." for _ in range(sentences))


def test_the_prompt_ends_on_a_full_stop():
    assert asr._prompt("Macron, Bardella") == "Macron, Bardella."
    assert asr._prompt("Macron, Bardella, ") == "Macron, Bardella."
    assert asr._prompt("") == ""
    long = asr._prompt(", ".join(["Élisabeth Borne"] * 200))
    assert long.endswith("Borne.") and len(long.encode("utf-8")) <= asr._PROMPT_BYTES


def test_a_starved_transcript_is_told_from_a_normal_one():
    normal = [TWord(t, 0, 0) for t in _long_text(40, 20).split()]
    starved = [TWord(t.rstrip("."), 0, 0) for t in _long_text(40, 20).split()]
    assert not asr.punctuation_starved(normal)
    assert asr.punctuation_starved(starved)
    assert not asr.punctuation_starved(starved[:100])  # too short to judge


def _store_old(ep, words_text, vocab="Bardella"):
    stored = {
        "episode_id": ep.id, "backend": "whisper-1", "model": "whisper-1", "lang": ep.lang, "vocab": vocab,
        "words": [{"text": t, "start": i * 0.3, "end": i * 0.3 + 0.3} for i, t in enumerate(words_text)],
        "segments": [{"start": 0.0, "end": len(words_text) * 0.3, "text": " ".join(words_text)}], "seams": [],
    }
    path = asr.transcript_path(ep)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(stored), encoding="utf-8")
    return path


def test_a_starved_transcript_from_the_old_prompt_is_redone_once(setup, ep):
    client = setup(response(), response())
    path = _store_old(ep, [t.rstrip(".") for t in _long_text(40, 20).split()])
    words = asr.transcribe(ep, vocab="Bardella")
    assert [w.text for w in words] == ["Hello", "there.", "We", "won", "big."]
    assert len(client.calls) == 1 and client.calls[0]["prompt"] == "Bardella."
    assert path.with_name(f"{ep.id}.starved.json").exists()
    assert json.loads(path.read_text(encoding="utf-8"))["prompt_style"] == asr._PROMPT_STYLE
    asr.transcribe(ep, vocab="Bardella")
    assert len(client.calls) == 1


def test_the_cost_line_counts_a_redo_as_a_paid_call(setup, ep):
    setup(response())
    assert asr.will_call(ep, "whisper-1")
    _store_old(ep, [t.rstrip(".") for t in _long_text(40, 20).split()])
    assert asr.will_call(ep, "whisper-1")
    _store_old(ep, _long_text(40, 20).split())
    assert not asr.will_call(ep, "whisper-1")


def test_a_punctuated_transcript_from_the_old_prompt_is_kept(setup, ep):
    client = setup(response())
    _store_old(ep, _long_text(40, 20).split())
    assert len(asr.transcribe(ep, vocab="Bardella")) == 800
    assert client.calls == []


def test_a_starved_transcript_from_the_current_prompt_is_not_paid_for_twice(setup, ep):
    client = setup(response())
    path = _store_old(ep, [t.rstrip(".") for t in _long_text(40, 20).split()])
    data = json.loads(path.read_text(encoding="utf-8"))
    data["prompt_style"] = asr._PROMPT_STYLE
    path.write_text(json.dumps(data), encoding="utf-8")
    assert len(asr.transcribe(ep, vocab="Bardella")) == 800
    assert client.calls == []


# --- the names in the whisper-1 prompt ----------------------------------------


def test_episode_names_reach_the_end_of_a_long_prompt(setup):
    import importlib

    run = importlib.import_module("politics.run")
    roster = [{"name": f"Personne Numero{i} De La Liste Politique"} for i in range(80)]
    episode = Episode(id="gj-0123456789", feed="grand-jury", show="Le Grand Jury", published="2026-11-09", lang="fr",
                      title="Le Grand Jury de Jean-Noël Barrot, ministre",
                      description="Ecoutez Le grand jury avec Olivier Bost du 08 novembre.",
                      page_url="https://x.example", media_url="https://cdn.example/a.mp3")
    feed = {"principal": ""}
    client = setup(response())
    asr.transcribe(episode, run.build_vocab(episode, feed, roster))
    prompt = client.calls[0]["prompt"]
    assert prompt.endswith("Jean-Noël Barrot.") and "Olivier Bost" in prompt
    assert len(prompt.encode("utf-8")) <= asr._PROMPT_BYTES


def test_the_principal_is_the_very_end_of_the_prompt(setup):
    import importlib

    run = importlib.import_module("politics.run")
    episode = Episode(id="sc-0123456789", feed="still-counting", show="Still Counting", published="2026-11-09", lang="en",
                      title="Who Will Democrats Nominate", description="Nate, Clare and Galen.",
                      page_url="https://x.example", media_url="https://cdn.example/a.mp3")
    client = setup(response())
    asr.transcribe(episode, run.build_vocab(episode, {"principal": "Nate Silver"}, []))
    assert client.calls[0]["prompt"].endswith("Nate Silver.")


def test_a_cache_hit_makes_no_call_whatever_the_vocab(setup, ep):
    """Why a first whisper-1 run matters: a stored transcript is never re-prompted."""
    client = setup(response())
    asr.transcribe(ep, vocab="Barrot")
    asr.transcribe(ep, vocab="Barrot, Halperin")
    assert len(client.calls) == 1


def test_sdk_objects_are_read_like_dicts(setup, ep):
    body = response()
    setup(SimpleNamespace(
        words=[SimpleNamespace(**w) for w in body["words"]],
        segments=[SimpleNamespace(**s) for s in body["segments"]],
    ))
    assert len(asr.transcribe(ep)) == 5


# ---------------------------------------------------------------- refusals


@pytest.mark.parametrize("bad,why", [
    ({"text": "hello", "segments": [{"start": 0, "end": 1, "text": "hello"}]}, "no word"),
    ({"words": [], "segments": [{"start": 0, "end": 1, "text": "x"}]}, "no word"),
    ({"words": [{"word": "x", "start": 0.1, "end": 0.2}]}, "no segments"),
    ({"words": [{"word": "x", "start": 0.1, "end": 0.2}], "segments": []}, "no segments"),
    ({"words": [{"word": "x", "start": None, "end": 0.2}],
      "segments": [{"start": 0, "end": 1, "text": "x"}]}, "usable timestamp"),
    ({"words": [{"word": "x", "start": 2.0, "end": 1.0}],
      "segments": [{"start": 0, "end": 1, "text": "x"}]}, "usable timestamp"),
    ({"words": [{"word": "x", "start": float("nan"), "end": 1.0}],
      "segments": [{"start": 0, "end": 1, "text": "x"}]}, "usable timestamp"),
    ({"words": [{"word": "a", "start": 0, "end": 0}, {"word": "b", "start": 0, "end": 0}],
      "segments": [{"start": 0, "end": 1, "text": "a b"}]}, "timestamp-free"),
    ({"words": [{"word": "x", "start": 0.1, "end": 0.2}],
      "segments": [{"start": None, "end": 1, "text": "x"}]}, "segment"),
])
def test_unusable_responses_are_refused_and_not_cached(setup, ep, bad, why):
    setup(bad)
    with pytest.raises(asr.AsrError, match=why):
        asr.transcribe(ep)
    assert not asr.transcript_path(ep).exists()


def test_one_bad_part_refuses_the_whole_episode(setup, ep, tmp_path):
    parts = [AudioPart(tmp_path / "p0.mp3", 0.0, 100.0), AudioPart(tmp_path / "p1.mp3", 70.0, 100.0)]
    setup(response(), {"words": [], "segments": []}, parts=parts)
    with pytest.raises(asr.AsrError):
        asr.transcribe(ep)
    assert not asr.transcript_path(ep).exists()


def test_api_errors_are_wrapped_without_the_key(setup, ep):
    setup(RuntimeError("Incorrect API key provided: sk-abcd1234efgh5678. Check it."))
    with pytest.raises(asr.AsrError) as caught:
        asr.transcribe(ep)
    assert "sk-abcd1234" not in str(caught.value)
    assert caught.value.__cause__ is None


def test_missing_key_raises(monkeypatch, ep):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(asr.AsrError, match="GROQ_API_KEY"):
        asr._client(asr.BACKENDS["groq"])


def test_unknown_backend_raises(monkeypatch, ep, tmp_path):
    monkeypatch.setattr(models, "DATA", tmp_path)
    monkeypatch.setenv("POLITICS_ASR", "whisper-9")
    with pytest.raises(asr.AsrError, match="unknown POLITICS_ASR"):
        asr.transcribe(ep)


# ---------------------------------------------------------------- multipart


def test_multipart_timestamps_are_absolute(setup, ep, tmp_path):
    first = response(" ".join(f"w{i}" for i in range(10)))
    second = response(" ".join(f"x{i}" for i in range(4)))
    setup(first, second, parts=[AudioPart(tmp_path / "p0.mp3", 0.0, 5.0),
                                AudioPart(tmp_path / "p1.mp3", 3000.0, 2.0)])
    words = asr.transcribe(ep)
    assert words[-1].start == 3001.5
    data = json.loads(asr.transcript_path(ep).read_text())
    assert data["segments"][-1]["start"] == 3000.0
    assert data["parts"] == 2


def overlapped(seed_words, overlap_at, offset, jitter):
    """The same speech heard by two passes whose timestamps disagree by `jitter`."""
    first = {
        "words": [{"word": w, "start": i * 1.0, "end": i * 1.0 + 0.2}
                  for i, w in enumerate(seed_words[:overlap_at + 20])],
        "segments": [{"start": 0.0, "end": overlap_at + 20.0, "text": " ".join(seed_words[:overlap_at + 20])}],
    }
    second = {
        "words": [{"word": w, "start": i - offset + jitter, "end": i - offset + jitter + 0.2}
                  for i, w in enumerate(seed_words) if i >= overlap_at],
        "segments": [{"start": 0.0, "end": 50.0, "text": " ".join(seed_words[overlap_at:])}],
    }
    return first, second


@pytest.mark.parametrize("jitter", [-0.6, -0.1, 0.0, 0.1, 0.6])
def test_seam_neither_loses_nor_doubles_a_word(setup, ep, tmp_path, jitter):
    speech = [f"word{i}" for i in range(120)]
    first, second = overlapped(speech, 50, 49.0, jitter)
    setup(first, second, parts=[AudioPart(tmp_path / "p0.mp3", 0.0, 70.0),
                                AudioPart(tmp_path / "p1.mp3", 49.0, 70.0)])
    words = asr.transcribe(ep)
    assert [w.text for w in words] == speech
    seams = json.loads(asr.transcript_path(ep).read_text())["seams"]
    assert seams[0]["method"] == "aligned"


def test_seam_ignores_truncated_words_at_the_audio_edge(setup, ep, tmp_path):
    speech = [f"word{i}" for i in range(120)]
    first, second = overlapped(speech, 50, 50.0, 0.0)
    first["words"][-1]["word"] = "wor"            # the cut landed inside a word
    second["words"][0]["word"] = "ord50"
    setup(first, second, parts=[AudioPart(tmp_path / "p0.mp3", 0.0, 70.0),
                                AudioPart(tmp_path / "p1.mp3", 50.0, 70.0)])
    assert [w.text for w in asr.transcribe(ep)] == speech


def test_repeated_phrase_does_not_pair_with_its_other_instance(setup, ep, tmp_path):
    chant = "we will win this".split()
    # Part 0 is cut after the first chant, part 1 starts inside it but has lost
    # its own first chant, so the only wording in common is ten seconds apart.
    first = {
        "words": [{"word": w, "start": float(i), "end": i + 0.2} for i, w in enumerate(chant)],
        "segments": [{"start": 0.0, "end": 4.0, "text": " ".join(chant)}],
    }
    second = {
        "words": [{"word": w, "start": float(i) + 10.0, "end": i + 10.2} for i, w in enumerate(chant)],
        "segments": [{"start": 10.0, "end": 14.0, "text": " ".join(chant)}],
    }
    setup(first, second, parts=[AudioPart(tmp_path / "p0.mp3", 0.0, 20.0),
                                AudioPart(tmp_path / "p1.mp3", 0.0, 20.0)])
    asr.transcribe(ep)
    assert json.loads(asr.transcript_path(ep).read_text())["seams"][0]["method"] == "timestamp"


def test_seam_with_no_shared_words_falls_back_and_says_so(setup, ep, tmp_path):
    first = {
        "words": [{"word": f"a{i}", "start": float(i), "end": i + 0.2} for i in range(60)],
        "segments": [{"start": 0.0, "end": 60.0, "text": "a"}],
    }
    second = {
        "words": [{"word": f"b{i}", "start": float(i), "end": i + 0.2} for i in range(60)],
        "segments": [{"start": 0.0, "end": 60.0, "text": "b"}],
    }
    setup(first, second, parts=[AudioPart(tmp_path / "p0.mp3", 0.0, 60.0),
                                AudioPart(tmp_path / "p1.mp3", 40.0, 60.0)])
    words = asr.transcribe(ep)
    stored = json.loads(asr.transcript_path(ep).read_text())
    assert stored["seams"] == [{"at": 50.0, "method": "timestamp"}]
    assert [w.text for w in words if w.start < 50.0][-1] == "a49"
    assert [w.text for w in words if w.start >= 50.0][0] == "b10"


def test_three_parts_stay_in_order(setup, ep, tmp_path):
    speech = [f"word{i}" for i in range(100)]

    def part(lo, hi):
        return {
            "words": [{"word": speech[i], "start": float(i - lo), "end": i - lo + 0.3}
                      for i in range(lo, hi)],
            "segments": [{"start": 0.0, "end": float(hi - lo), "text": " ".join(speech[lo:hi])}],
        }

    setup(part(0, 40), part(30, 70), part(60, 100), parts=[
        AudioPart(tmp_path / "p0.mp3", 0.0, 40.0),
        AudioPart(tmp_path / "p1.mp3", 30.0, 40.0),
        AudioPart(tmp_path / "p2.mp3", 60.0, 40.0),
    ])
    words = asr.transcribe(ep)
    assert [w.text for w in words] == speech
    assert [w.start for w in words] == [float(i) for i in range(100)]


# ---------------------------------------------------------------- cache


def test_cache_round_trip_and_segments_stored(setup, ep):
    client = setup(response())
    first = asr.transcribe(ep, vocab="Macron")
    second = asr.transcribe(ep, vocab="Macron")
    assert first == second
    assert len(client.calls) == 1
    segments = asr.load_segments(ep)
    assert segments[0]["text"] == "Hello there. We won big."
    assert segments[0]["no_speech_prob"] == 0.01
    assert "tokens" not in segments[0]
    assert asr.transcript_path(ep) == models.DATA / "transcripts" / "show-0123456789.json"


def test_corrupt_cache_is_redone(setup, ep):
    client = setup(response())
    asr.transcribe(ep)
    asr.transcript_path(ep).write_text("{ cut off")
    client.responses.append(response())
    asr.transcribe(ep)
    assert len(client.calls) == 2


def test_empty_cache_is_redone(setup, ep):
    client = setup(response())
    asr.transcribe(ep)
    asr.transcript_path(ep).write_text(json.dumps({"backend": "whisper-1", "words": [], "segments": []}))
    client.responses.append(response())
    assert asr.transcribe(ep)
    assert len(client.calls) == 2


def test_switching_backend_never_returns_the_other_transcript(setup, ep, monkeypatch):
    client = setup(response("One two three four."), response("Five six seven eight."))
    openai_words = [w.text for w in asr.transcribe(ep)]

    monkeypatch.setenv("POLITICS_ASR", "groq")
    groq_words = [w.text for w in asr.transcribe(ep)]
    assert groq_words != openai_words
    assert len(client.calls) == 2

    # Going back costs nothing and restores what was paid for.
    monkeypatch.setenv("POLITICS_ASR", "whisper-1")
    assert [w.text for w in asr.transcribe(ep)] == openai_words
    monkeypatch.setenv("POLITICS_ASR", "groq")
    assert [w.text for w in asr.transcribe(ep)] == groq_words
    assert len(client.calls) == 2
    assert json.loads(asr.transcript_path(ep).read_text())["backend"] == "groq"


# ---------------------------------------------------------------- the real SDK


@pytest.mark.parametrize("backend,key_env,model,host,path", [
    ("whisper-1", "OPENAI_API_KEY", "whisper-1", "api.openai.com", "/v1/audio/transcriptions"),
    ("groq", "GROQ_API_KEY", "whisper-large-v3", "api.groq.com", "/openai/v1/audio/transcriptions"),
])
def test_wire_format_through_the_real_sdk(monkeypatch, tmp_path, ep, backend, key_env, model, host, path):
    httpx = pytest.importorskip("httpx")
    openai = pytest.importorskip("openai")
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"fake-mp3-bytes")
    monkeypatch.setattr(models, "DATA", tmp_path / "data")
    monkeypatch.setattr(sources, "audio_parts", lambda episode: [AudioPart(audio, 0.0, 10.0)])
    monkeypatch.setenv("POLITICS_ASR", backend)
    monkeypatch.setenv(key_env, "test-key-value")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    seen = {}

    def handler(request):
        seen["url"] = request.url
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.read()
        return httpx.Response(200, json={
            "task": "transcribe", "language": "english", "duration": 10.0, "text": "Hello there.",
            "words": [{"word": "Hello", "start": 0.1, "end": 0.4}, {"word": "there", "start": 0.5, "end": 0.9}],
            "segments": [{"id": 0, "seek": 0, "start": 0.1, "end": 0.9, "text": " Hello there.",
                          "tokens": [1], "temperature": 0.0, "avg_logprob": -0.1,
                          "compression_ratio": 1.0, "no_speech_prob": 0.0}],
        })

    real = openai.OpenAI
    monkeypatch.setattr(openai, "OpenAI", lambda **options: real(
        http_client=httpx.Client(transport=httpx.MockTransport(handler)), **options))

    words = asr.transcribe(ep, vocab="Bardella")

    assert [w.text for w in words] == ["Hello", "there."]
    assert seen["url"].host == host and seen["url"].path == path
    assert seen["auth"] == "Bearer test-key-value"
    body = seen["body"].decode("utf-8", "replace")
    assert f'name="model"\r\n\r\n{model}' in body
    assert 'name="response_format"\r\n\r\nverbose_json' in body
    assert 'name="timestamp_granularities[]"\r\n\r\nword' in body
    assert 'name="timestamp_granularities[]"\r\n\r\nsegment' in body
    assert 'name="language"\r\n\r\nen' in body
    # Groq loses whole stretches of speech when prompted, so it is never sent one.
    assert ('name="prompt"\r\n\r\nBardella' in body) is (model == "whisper-1")
    assert "fake-mp3-bytes" in body
