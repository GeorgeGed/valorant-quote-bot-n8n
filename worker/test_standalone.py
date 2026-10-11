"""The deck leads with the cards George can post without doing any work.

4 October. He read a deck where cards kept arriving without their subject —
"feels like some of these fns quotes are still losing context" — and chose to
keep every card but lead with the ones that stand on their own.

The model call is stubbed in every test here. None of these are about its
judgement; they are about the three things that must hold whatever it answers:
nothing is dropped, nothing is rewritten, and a failed call leaves the deck
exactly as it was.

One calibration note worth keeping. The first version of the prompt asked
whether a reader "would know what is being claimed and who it is about", and it
answered needs_setup for all 87 cards — including "I feel like APAC ranked,
people try way harder", which is a complete thought that names nobody. A sort
where every card scores the same sorts nothing. The test is whether the quote is
SELF-CONTAINED, not whether it names a team.
"""

import standalone as sa

WORDS = [{"text": "hello", "start": 0.0, "end": 0.4}]


def card(quote: str, **extra) -> dict:
    out = {
        "verbatimQuote": quote,
        "leadIn": "on Paper Rex",
        "startSeconds": 0.0,
        "endSeconds": 0.4,
        "vodUrl": "https://twitch.tv/videos/1",
        "verify": [],
    }
    out.update(extra)
    return out


def stub(monkeypatch, *answers):
    """Answer each call in turn, repeating the last answer thereafter."""
    calls = list(answers)

    def fake(prompt, api_key, model):
        return calls.pop(0) if len(calls) > 1 else calls[0]

    monkeypatch.setattr(sa, "_ask", fake)


def test_the_deck_leads_with_cards_that_stand_alone(monkeypatch):
    stub(monkeypatch,
         {"verdict": "needs_setup", "missing": "which team"},
         {"verdict": "stands_alone", "missing": ""})
    weak = card("They are the best shift holders in the game")
    strong = card("Paper Rex are the best team in the world on this patch")

    out, counts = judge([weak, strong])
    assert out[0] is strong, "a postable card must not sit behind a fragment"
    assert counts == {"needs_setup": 1, "stands_alone": 1}


def judge(cards):
    return sa.judge_and_order(cards, {"https://twitch.tv/videos/1": WORDS},
                              api_key="test", model="test", workers=1)


def test_nothing_is_ever_dropped(monkeypatch):
    # He chose "lead with the ones that work", not "hold the rest".
    stub(monkeypatch, {"verdict": "needs_setup", "missing": "which team"})
    cards = [card(f"quote number {i} about them") for i in range(5)]
    out, _ = judge(cards)
    assert len(out) == 5


def test_no_quote_is_ever_rewritten(monkeypatch):
    stub(monkeypatch, {"verdict": "needs_setup", "missing": "which team"})
    original = "They are the best shift holders in the game"
    out, _ = judge([card(original)])
    assert out[0]["verbatimQuote"] == original, "this module may only sort and annotate"


def test_the_reason_lands_on_the_card_as_a_note(monkeypatch):
    stub(monkeypatch, {"verdict": "needs_setup", "missing": "which team is meant — KC is only in the lead-in"})
    out, _ = judge([card("They are the best shift holders in the game")])
    assert any("NEEDS SETUP TO POST" in note for note in out[0]["verify"])
    assert "KC" in out[0]["_standaloneMissing"]


def test_a_failed_call_leaves_the_deck_alone(monkeypatch):
    def boom(prompt, api_key, model):
        raise RuntimeError("502 from the provider")
    monkeypatch.setattr(sa, "_ask", boom)
    first = card("Paper Rex are the best team in the world right now")
    second = card("Astra is hugely undervalued on this map pool")
    out, counts = judge([first, second])
    assert [c["verbatimQuote"] for c in out] == [
        first["verbatimQuote"], second["verbatimQuote"],
    ], "order must not change"
    assert "stands_alone" not in counts, "nothing may be claimed as judged"


def test_the_regex_overrules_a_model_that_says_a_fragment_is_fine(monkeypatch):
    # Measured: the model called 8 cards self-contained that were not, and the
    # regex had already caught 5 of them.
    stub(monkeypatch, {"verdict": "stands_alone", "missing": ""})
    out, counts = judge([card("They are the best shift holders in the game")])
    assert out[0]["_standalone"] == "needs_setup"
    assert counts == {"needs_setup": 1}


def test_a_held_voice_outranks_both_of_them(monkeypatch):
    # The voice check reads the audio register, not the wording, so it wins.
    stub(monkeypatch, {"verdict": "stands_alone", "missing": ""})
    out, _ = judge([card("Paper Rex are the best team in the world", voiceUnverified=True)])
    assert out[0]["_standalone"] == "voice_doubt"


def test_voice_doubts_sink_to_the_bottom(monkeypatch):
    stub(monkeypatch, {"verdict": "stands_alone", "missing": ""})
    held = card("Paper Rex looked sharp all series", voiceUnverified=True)
    fine = card("Astra is hugely undervalued on this map pool")
    out, _ = judge([held, fine])
    assert out[0] is fine and out[-1] is held


def test_the_window_marks_the_quote_and_never_sends_the_whole_transcript():
    words = [{"text": w, "start": i * 1.0, "end": i * 1.0 + 0.5}
             for i, w in enumerate("a b c d e f g h i j".split())]
    window = sa.window_for(words, 4.0, 5.5, before=2.0, after=2.0)
    assert ">>>" in window and "<<<" in window
    assert " a " not in f" {window} ", "a word 4 seconds before the window must not be in it"
