"""The model asks for a longer quote; these rails decide whether it gets one.

Every test here stubs the model call, because none of them are about the model.
They are about what happens to what it returns. The story behind them is in
context_repair's docstring: a character floor in the selection prompt made the
model invent quotes outright ("This meta is heavily favoring aggressive
playstyles..."), and a purely deterministic span extension attached the wrong
subject to five cards out of nine. What survived both is this: the model may
only ask, and the transcript decides.
"""

import context_repair as cr
from matching import Word

SPEAKER = "tenz"

TRANSCRIPT = (
    "I was watching Paper Rex last night and honestly they looked sharp "
    "they are the best team in the world on this patch and nobody is close "
    "anyway lets get back into the queue"
)


def words_from(text: str, start: float = 0.0, per_word: float = 0.4) -> list[Word]:
    out, at = [], start
    for token in text.split():
        out.append(Word(text=token, start=at, end=at + per_word))
        at += per_word
    return out


WORDS = words_from(TRANSCRIPT)


def span_of(phrase: str) -> tuple[float, float]:
    """Timestamps of a phrase inside TRANSCRIPT, as the matcher would report."""
    tokens = TRANSCRIPT.split()
    target = phrase.split()
    for i in range(len(tokens) - len(target) + 1):
        if tokens[i : i + len(target)] == target:
            return WORDS[i].start, WORDS[i + len(target) - 1].end
    raise AssertionError(f"{phrase!r} is not in the fixture transcript")


DANGLING = "they are the best team in the world on this patch and nobody is close"
START, END = span_of(DANGLING)


def card(**extra) -> dict:
    out = {
        "startSeconds": START,
        "endSeconds": END,
        "verbatimQuote": DANGLING,
        "tweetDraft": "",
        "leadIn": "on Paper Rex's level",
        "verify": [],
        "corrections": [],
        "transcriptConfidence": 0.95,
    }
    out.update(extra)
    return out


def stub(monkeypatch, verdict: str, quote: str, names: str = "Paper Rex"):
    monkeypatch.setattr(
        cr, "_ask",
        lambda *a, **k: {"verdict": verdict, "quote": quote, "names": names, "why": "test"},
    )


def repair(**kw):
    return cr.repair_card(
        kw.pop("card", None) or card(), WORDS, SPEAKER,
        api_key="test", model="test", full_transcript=TRANSCRIPT, **kw,
    )


def test_a_real_extension_is_accepted_and_rebuilt_from_the_transcript(monkeypatch):
    stub(monkeypatch, "extend",
         "I was watching Paper Rex last night and honestly they looked sharp " + DANGLING)
    out, reason = repair()
    assert reason == "extended", reason
    assert out is not None
    assert "Paper Rex" in out["verbatimQuote"], "the extension has to name the subject"
    assert out["startSeconds"] < START, "the span really grew at the front"
    assert any("CONTEXT RESTORED" in note for note in out["verify"])


def test_a_card_that_already_reads_alone_is_left_alone(monkeypatch):
    stub(monkeypatch, "reads_alone", "")
    out, reason = repair()
    assert out is None
    assert reason == "reads_alone"


def test_cannot_fix_leaves_the_card_as_it_shipped(monkeypatch):
    stub(monkeypatch, "cannot_fix", "")
    out, reason = repair()
    assert out is None
    assert reason == "cannot_fix"


def test_an_invented_quote_is_thrown_away(monkeypatch):
    # This is what the character floor produced for real: fluent, plausible,
    # and nowhere in the transcript. The matcher is the only thing that caught
    # it then, and it is the only thing that catches it here.
    stub(monkeypatch, "extend",
         "Paper Rex are heavily favoring aggressive playstyles and teams that "
         "can't keep up are falling behind fast. It's a sink or swim situation.")
    out, reason = repair()
    assert out is None
    assert "could not be located" in reason


def test_a_paraphrase_of_the_real_words_is_thrown_away(monkeypatch):
    # Close enough to read as the same claim, not the words that were said.
    stub(monkeypatch, "extend",
         "I was watching Paper Rex last night and frankly they appeared sharp; "
         "they are certainly the finest team in the world on this patch")
    out, reason = repair()
    assert out is None, "a tidied-up version of a real quote is still a misquote"


def test_a_span_that_does_not_contain_the_original_is_refused(monkeypatch):
    # A different moment that happens to match well is not a repair.
    stub(monkeypatch, "extend", "anyway lets get back into the queue")
    out, reason = repair()
    assert out is None
    assert reason in {"proposal is not longer", "located span does not contain the original quote"}


def test_the_card_survives_a_model_failure(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("502 from the provider")
    monkeypatch.setattr(cr, "_ask", boom)
    out, reason = repair()
    assert out is None, "a failed repair must never lose the card"
    assert "call failed" in reason


def test_an_extension_into_a_second_voice_is_refused(monkeypatch):
    # The hazard that cost four cards in the stitch dry run: these transcripts
    # carry co-hosts with no marker, so agreement in the added words means the
    # quote is about to be attributed to the wrong person.
    text = (
        "they are the best team in the world on this patch "
        "yeah i agree with that completely mate and i would say the same thing myself too"
    )
    words = words_from(text)
    # The card must END at "patch" — index 10 — so that "yeah i agree" falls in
    # the ADDED words, which is where the guard looks.
    assert words[10].text == "patch" and words[11].text == "yeah"
    start, end = words[0].start, words[10].end
    monkeypatch.setattr(
        cr, "_ask",
        lambda *a, **k: {"verdict": "extend", "quote": text, "names": "", "why": "test"},
    )
    out, reason = cr.repair_card(
        {"startSeconds": start, "endSeconds": end,
         "verbatimQuote": " ".join(w.text for w in words[:11]),
         "leadIn": "on Paper Rex", "verify": [], "corrections": []},
        words, SPEAKER, api_key="test", model="test", full_transcript=text,
    )
    assert out is None
    assert "unsafe" in reason, reason


def test_the_window_marks_the_quote_for_the_model():
    window = cr.window_for(WORDS, START, END)
    assert ">>>" in window and "<<<" in window
    assert "I was watching Paper Rex" in window, "the fix has to be visible in the window"
