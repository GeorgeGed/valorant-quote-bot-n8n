"""A card must be able to skip a weak stretch and still be the speaker's words.

George, 23 September 2026, holding his own post beside the card the deck sent:
"this happens consistently, you need to make sure you include the juiciest parts".
The deck had spent three lines on the run-up and stopped at the moment the rant
got good.
"""

from matching import Word, find_quote


def words(text: str) -> list[Word]:
    return [Word(w, i * 0.5, i * 0.5 + 0.4) for i, w in enumerate(text.split())]


MINI = words(
    "I don't care that XLG were dog shit. The fact is they're going to Champs. "
    "Yeah, it's bad. China's bad. China is still the worst region. "
    "I mean it's whatever man, chat is going crazy. "
    "I would defend EMEA as the 3rd best region until my death. Like genuinely. "
    "There is no way I was watching VALORANT as bad as that"
)


def test_a_cut_keeps_both_sides_verbatim_and_marks_the_gap():
    match = find_quote(
        "China's bad. China is still the worst region... "
        "I would defend EMEA as the 3rd best region until my death... "
        "There is no way I was watching VALORANT as bad as that",
        MINI,
    )
    assert match is not None
    assert match.verbatim_quote == (
        "China's bad. China is still the worst region... "
        "I would defend EMEA as the 3rd best region until my death... "
        "There is no way I was watching VALORANT as bad as that"
    )
    # The clip still runs from the first word to the last, including what was cut.
    assert match.start_seconds == MINI[18].start
    assert match.end_seconds == MINI[-1].end


def test_the_run_up_can_be_left_behind():
    match = find_quote("China's bad. China is still the worst region.", MINI)
    assert match is not None
    assert match.verbatim_quote == "China's bad. China is still the worst region."


def test_a_cut_may_not_jump_across_the_stream():
    far = words("China is still the worst region. " + ("filler words here " * 20) + "I would defend EMEA")
    assert find_quote("China is still the worst region... I would defend EMEA", far) is None


def test_pieces_must_run_forwards():
    assert find_quote(
        "There is no way I was watching VALORANT as bad as that... China's bad. China is still the worst region.",
        MINI,
    ) is None


def test_no_cut_marker_when_nothing_was_skipped():
    match = find_quote("Yeah, it's bad... China's bad.", MINI)
    assert match is not None
    assert "..." not in match.verbatim_quote


def test_an_unmatched_piece_rejects_the_whole_quote():
    assert find_quote("China is still the worst region... Tarik is the best watch party host", MINI) is None
