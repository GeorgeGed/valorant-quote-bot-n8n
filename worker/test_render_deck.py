"""The review deck's buttons must never fail silently.

The first deck shipped with dead Approve buttons. The cause was one line:

    if (window.hermes && window.hermes.send) window.hermes.send(prompt);

`window.hermes` exists for INLINE widgets only, not in the preview pane where
the deck was opened. Every click did nothing, showed nothing, and logged
nothing — the worst kind of failure, because the page looked correct.

So the contract is: a click always changes the page, whether or not the
bridge is there. These tests parse the generated HTML/JS for that guarantee.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

import render_deck
from render_deck import build
from tweet_compose import weighted_length

CARDS = [
    {
        "tweetDraft": '🎙️ FNS 🇨🇦 on Paper Rex:\n\n"They overheat."\n\n[FNS Stream, Aug 29]',
        "vodUrl": "https://www.twitch.tv/videos/2860048446",
        "startSeconds": 3725.0, "endSeconds": 3730.0,
        "verbatimQuote": "They overheat.", "shelfLife": "evergreen",
        "_streamer": "fns", "aboutTeam": "Paper Rex", "images": [],
        "verify": [], "imageWarnings": [],
    },
    {
        "tweetDraft": '🎙️ Sliggy 🇬🇧 on KC:\n\n"Greatest bounce back."\n\n[Sliggy Stream, Aug 30]',
        "vodUrl": "https://www.youtube.com/watch?v=abc12345678",
        "startSeconds": 60.0, "endSeconds": 64.0,
        "verbatimQuote": "Greatest bounce back.", "shelfLife": "week",
        "_streamer": "sliggy", "aboutTeam": "Karmine Corp", "images": [],
        "verify": ["'Kyson' is not in roster.json"], "imageWarnings": [],
    },
]


@pytest.fixture
def page():
    return build(CARDS)


def embedded_cards(html: str) -> list[dict]:
    match = re.search(r"const CARDS = (\[.*?\]);\n", html, re.S)
    assert match, "card payload not embedded"
    return json.loads(match.group(1))


# ----------------------------------------------------- one scrollable page

def test_every_card_is_on_the_page_at_once(page):
    """Not one-at-a-time: the editor asked to scroll through all of them."""
    assert len(embedded_cards(page)) == len(CARDS)


def test_no_paging_state_remains(page):
    """The old deck advanced an index on each verdict. It must not any more."""
    assert "at++" not in page
    assert "function next()" not in page


def test_cards_render_into_a_scrolling_list(page):
    assert "deck.appendChild(cardEl(card))" in page
    assert "position: sticky" in page          # header stays while scrolling


# --------------------------------------------------- the bridge, and its absence

def test_no_silent_no_op_bridge(page):
    """The exact line that shipped dead buttons must not come back."""
    assert "if (window.hermes && window.hermes.send) window.hermes.send(prompt);" not in page


def test_bridge_reports_which_path_it_took(page):
    """send/blocked/nobridge — the caller must be able to tell them apart."""
    for outcome in ("'sent'", "'blocked'", "'nobridge'"):
        assert outcome in page


def test_a_missing_bridge_is_shown_not_swallowed(page):
    """A click with no bridge must say so and hand over the prompt.

    This pinned the exact sentence, so rewording the message failed the test
    while the guarantee was untouched. What matters is that the no-bridge
    path marks the card bad and puts the prompt somewhere George can copy
    it — never that it reads one particular way.
    """
    assert "bridge" in page.lower()            # the cause is named to the reader
    assert "said.className = 'said bad';" in page
    assert 'box.className = \'fallback\'; box.rows = 2; box.value = prompt;' in page


def test_a_click_always_marks_the_card(page):
    """State changes before the bridge is even attempted."""
    assert "host.dataset.state = verdict" in page
    assert "b.disabled = true" in page


def test_parent_frame_bridge_is_tried_too(page):
    """Inline widgets render in an iframe; the bridge may be on the parent."""
    assert "window.parent.hermes" in page


# ------------------------------------------------------------- the prompts

def test_approve_prompt_says_do_not_post(page):
    assert "Do not post it." in page


# --------------------------------------------------- composing on X for real

def test_the_button_cannot_publish(page):
    """The never-post guarantee, checked on the generated page.

    Nothing here opens X at all now — the operator does that themselves — so
    the page must contain no post control and no submit shortcut.
    """
    for forbidden in ['data-testid="tweetButton"',
                      "tweetButtonInline",
                      "metaKey: true, key: 'Enter'",
                      "ctrlKey: true, key: 'Enter'"]:
        assert forbidden not in page, f"page contains a publish path: {forbidden}"


def test_the_exact_card_text_is_what_gets_copied(page):
    """Copied from card.text — never a rebuilt or re-escaped string."""
    # The deck can now be edited in place, so the copy button sends whatever
    # is on screen — but it must still be a STRING THE DECK WAS GIVEN OR
    # GEORGE TYPED, never one the page reassembled from its own rendering.
    # textOf() is that guarantee: the card's own text until he changes it.
    assert "navigator.clipboard.writeText(text)" in page
    assert "const text = textOf(card);" in page
    assert "const textOf = card => (card.id in edits) ? edits[card.id] : card.text;" in page


def test_no_popup_is_opened(page):
    """The popup route was removed at the operator's request.

    X's intent URL did not fill the composer for them, and window.open added a
    popup blocker to fight for no benefit. Copy and download are what work.
    """
    code = "\n".join(l for l in page.splitlines() if not l.strip().startswith("//"))
    assert "window.open" not in code


def test_the_encoded_text_round_trips_exactly():
    """The prefill must not alter the card.

    This is the claim the earlier clipboard-only version was built to avoid,
    so it is worth asserting rather than assuming: percent-encoding preserves
    the blank lines that ARE the card format.
    """
    import urllib.parse
    text = CARDS[0]["tweetDraft"]
    assert urllib.parse.unquote(urllib.parse.quote(text, safe="")) == text
    assert text.count("\n\n") >= 1, "fixture must contain the blank lines at issue"


def test_downloads_are_staggered(page):
    """Chrome drops multiple downloads fired in one tick.

    The second image never arrived, which read as 'only one image works'.
    """
    body = page.split("function saveImages")[1]
    assert "setTimeout" in body
    assert "i * 400" in body


def test_images_are_inlined_only_when_asked():
    """Full-size files multiply the page size, so a review deck omits them."""
    review = build(CARDS)
    payload = json.loads(
        re.search(r"const CARDS\s*=\s*(\[.*?\]);", review, re.S).group(1))
    assert payload[0]["files"] == []


def test_a_missing_image_file_never_breaks_the_page():
    """A path that does not exist yields no file, not an exception."""
    card = dict(CARDS[0])
    card["images"] = [{"path": "/nowhere/missing.jpg", "subject": "X"}]
    html = build([card], with_downloads=True)
    payload = json.loads(
        re.search(r"const CARDS\s*=\s*(\[.*?\]);", html, re.S).group(1))
    assert payload[0]["files"] == [""]


def test_saving_images_reports_when_the_deck_has_none(page):
    """Silent no-ops are the bug this whole file exists for."""
    # The message is no longer gated on the `quiet` flag. composeOnX called
    # saveImages quietly, so a deck built without --with-images copied the
    # text, said "images saving", and saved nothing — which is what George
    # hit. A button that does nothing must say nothing happened.
    assert "No image files in this deck" in page
    assert "function saveImages(card, host, quiet) {" in page
    assert "if (!quiet) {\n      said.textContent" not in page


def test_prompts_carry_the_card_id(page):
    assert "id ${card.id}" in page


def test_reject_prompt_feeds_the_selection_prompt(page):
    assert "selection prompt learns" in page


# ------------------------------------------------------------- card content

def test_vod_deep_link_carries_the_seconds_unit(page):
    """Both hosts take seconds — as long as the unit is there.

    I claimed Twitch ignored "?t=3493s" and wanted 1h23m45s, and changed the
    deck on that. It was wrong: measured against a live partner VOD, both
    "?t=3493s" and "?t=0h58m13s" seek to 3493, and only a bare unitless
    "?t=3493" is dropped. So the unit is the thing worth pinning.

    Twice now. On 9 November I made the same claim again, from the same
    reasoning — the rest of the desk formats h/m/s, so the deck looked wrong —
    and a second independent measurement said the same thing: ?t=5505s landed
    at 5506. The format has never been the defect. This assertion exists to
    stop a third attempt.
    """
    assert "(card.vod.includes('youtube') ? '&t=' : '?t=')" in page
    assert "+ 's'" in page
    assert "'?t=' + t + 's'" not in page, "the link must carry the lead-in margin"


def test_vod_deep_link_opens_just_before_the_first_word(page):
    """Twitch snaps to a keyframe FORWARD, so an exact link starts mid-word.

    Measured: a request for 3493 landed at 3493 and a request for 5505 landed
    at 5506 — never earlier. make_cards.py:72, audit.py:543 and lib/format.ts
    all back off two seconds for this reason; the deck did not, so every card
    George opened from the deck began a word or two in.

    The margin goes on the LINK only. card.at keeps the true start, because the
    stamp beside the link is what tells him where the quote really begins.
    """
    assert "Math.max(0, t - 2) + 's'" in page
    assert '"at": int(card.get("startSeconds") or 0)' not in page  # not shifted at source


def test_vod_deep_link_does_not_staple_a_query_onto_a_query(page):
    """A vodUrl carrying "?filter=archives" would build "...?filter=archives?t=".

    Twitch ignores that silently and opens at 0:00 — the one failure mode on
    this path that reports nothing. No URL in today's batch has a query, so
    this is a latent case, which is exactly when it is cheapest to close.
    """
    assert "card.vod.split('?')[0]" in page


def test_an_expired_twitch_vod_is_not_offered_as_a_live_link(page):
    """Twitch deletes a partner's VODs after 60 days.

    Measured 8 November: of the 21 distinct Twitch VODs across every batch on
    disk, none still existed, while all 23 YouTube sources resolved. The deck
    offered every one of them the same confident "Hear it said" link, and
    George clicked one and got "unless you've got a time machine".
    """
    assert "ageDays > 60" in page and "VOD expired" in page
    # ...and it keeps the link when the desk cannot date the VOD, rather than
    # hiding a source that may well be alive.
    assert "ageDays != null" in page


def test_the_timestamp_shows_the_hour(page):
    """"0:58" for 3493 seconds reads as fifty-eight seconds."""
    assert "${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}" in page


def test_over_length_cards_are_flagged():
    """An over-length card must be marked, in the payload and on the page.

    This asserted the literal `card.chars > 280` until the deck was
    redesigned and the flag became a filled budget gauge. A test that pins
    one expression passes or fails on the spelling rather than on whether
    George can see that a card is dead, so it now builds a real over-length
    card and checks the mark instead.
    """
    long_draft = ('🎙️ FNS 🇨🇦 on Paper Rex:\n\n"' + "They overheat. " * 30
                  + '"\n\n[FNS Stream, Aug 29]')
    html = build([dict(CARDS[0], tweetDraft=long_draft), CARDS[1]])
    over, under = embedded_cards(html)

    assert over["chars"] > 280 and over["over"] == over["chars"] - 280
    assert under["chars"] <= 280 and under["over"] == 0

    # The static fallback says it in words, for a frame where scripts cannot run.
    assert f"OVER by {over['over']}" in html
    # ...and the built card boxes it and marks the run past the limit.
    # No longer an alarm. George posts longer than 280 — "it's fine if
    # they're over 280 characters, that's not a problem" — so the count is
    # information in the meta line and the red run through his words is gone.
    assert "<mark>" not in html
    assert "${charsOf(card)} chars" in html

    # The mark starts exactly where X's count crosses 280, so the operator can
    # see the place rather than counting backwards from the end.
    assert over["overFrom"] == render_deck.cut_index(over["text"])
    assert weighted_length(over["text"][: over["overFrom"]]) == 280
    assert under["overFrom"] is None


def test_a_url_costs_twenty_three_wherever_the_limit_falls():
    """X counts every link as 23 characters, long or short.

    Walking the draft one character at a time puts the mark in the wrong
    place on any card carrying a link — it would run out of budget inside
    the URL instead of 23 characters after it started.
    """
    link = "https://www.twitch.tv/videos/" + "9" * 90
    text = "a" * 260 + " " + link + " tail"
    assert render_deck.cut_index(text) == 260 + 1   # the URL itself tips it over
    assert render_deck.cut_index("a" * 100 + link) is None   # 100 + 23 fits


def test_the_no_script_fallback_is_injected_exactly_once():
    """The cards are injected by matching the empty deck container's tag.

    `str.replace` has no count by default, so when a CSS comment in the
    template quoted that same tag, every card was written into the comment
    as well — and rendered_deck_counts, which counts data-review-card, then
    reported twice as many cards as the deck held.
    """
    html = build(CARDS)
    marked = re.findall(r'<[^>]*data-review-card\s*=\s*["\']1["\'][^>]*>', html)
    assert len(marked) == len(CARDS)


def test_verify_notes_reach_the_page(page):
    assert "Kyson" in page


def test_html_in_a_quote_cannot_break_the_page():
    """A quote is speech, and speech can contain anything.

    A literal "</script>" in the data ends the script block early and breaks
    the whole page — the browser does not care that it sits inside a JSON
    string. It must be escaped in the payload AND in the rendered card.
    """
    hostile = dict(CARDS[0],
                   tweetDraft='<script>window.PWNED=1</script> & "quoted"',
                   verbatimQuote="x")
    html = build([hostile])

    # The script block must not be terminated by the data.
    assert "</script>" not in html[:html.rindex("</script>")]
    # ...and the payload still decodes back to exactly what was said.
    assert embedded_cards(html)[0]["text"] == '<script>window.PWNED=1</script> & "quoted"'


def test_atomic_deck_publish_keeps_old_file_until_complete_replace(
        tmp_path, monkeypatch):
    out = tmp_path / "sep07.html"
    out.write_text("old complete deck")
    real_replace = os.replace
    observed = []

    def checked_replace(source, destination):
        observed.append((Path(source).read_text(), Path(destination).read_text()))
        real_replace(source, destination)

    monkeypatch.setattr(render_deck.os, "replace", checked_replace)
    render_deck.atomic_write_text(out, "new complete deck")

    assert observed == [("new complete deck", "old complete deck")]
    assert out.read_text() == "new complete deck"
    assert list(tmp_path.glob("*.tmp")) == []


# A held card kept its topic. Replacing the whole header line with "UNVERIFIED
# SPEAKER:" threw the lead-in away too, so the card read as a contextless
# fragment — George, 20 September: "the quotes are missing context sometimes".

def test_a_held_card_keeps_its_topic_but_loses_the_name():
    import render_deck

    html = render_deck.build([{
        "_streamer": "subroza",
        "leadIn": "his last two games",
        "voiceUnverified": True,
        "tweetDraft": '🎙️ Subroza 🇲🇦 on his last two games:\n\n'
                      '"These last two games have been so bad"',
        "images": [],
    }])
    assert "UNVERIFIED SPEAKER on his last two games:" in html
    assert "Subroza 🇲🇦 on his last two games" not in html


def test_a_held_card_with_no_lead_in_still_hides_the_name():
    import render_deck

    html = render_deck.build([{
        "_streamer": "subroza",
        "voiceUnverified": True,
        "tweetDraft": '🎙️ Subroza 🇲🇦 on something:\n\n"a take"',
        "images": [],
    }])
    assert "UNVERIFIED SPEAKER:" in html
    assert "Subroza 🇲🇦" not in html


# ---------------------------------------------------- notes, by what they are

def test_an_unrecognised_warning_stays_loud():
    """_warnings is mixed, and the unknown case must fail safe.

    It carries both the attribution verdict — "this may not be the streamer",
    which is the note that ten sliggy cards went out without — and routine
    corrections the desk already applied. Only the corrections may be
    demoted. Anything the classifier does not recognise is a flag, because a
    note nobody reads is the defect this codebase keeps relearning.
    """
    card = dict(CARDS[0], _warnings=[
        "speaker may not be sliggy — two voices in the clip",
        "name repaired: leviathan -> Leviatán",
    ])
    kinds = {note["full"]: note["kind"] for note in render_deck.classify_notes(card)}
    assert kinds["speaker may not be sliggy — two voices in the clip"] == "flag"
    assert kinds["name repaired: leviathan -> Leviatán"] == "fixed"


def test_every_note_survives_classification():
    card = dict(CARDS[0],
                verify=["'Backside' is not in roster.json — confirm it is a real name"],
                imageWarnings=["second image is Ivy, the subject of the quote"],
                _warnings=["team casing: Loud -> LOUD"])
    notes = render_deck.classify_notes(card)
    assert [n["kind"] for n in notes] == ["check", "photo", "fixed"]
    assert {n["full"] for n in notes} == {
        "'Backside' is not in roster.json — confirm it is a real name",
        "second image is Ivy, the subject of the quote",
        "team casing: Loud -> LOUD",
    }
    # The chip shows the part before the em dash; the rest is one click away.
    check = notes[0]
    assert check["label"] == "'Backside' is not in roster.json"
    assert check["rest"] == "confirm it is a real name"


def test_the_editor_counts_characters_the_way_python_does(page):
    """The deck lets George cut a card by hand, so the page counts too.

    Two counts of the same string that disagree would show him 279/280 on a
    draft X refuses. The renderer writes the constants in from tweet_compose
    rather than the template hard-coding them.
    """
    from tweet_compose import TWEET_LIMIT as LIMIT, URL_WEIGHT as WEIGHT
    assert f"const URL_WEIGHT = {WEIGHT};" in page
    assert f"const LIMIT = {LIMIT};" in page
    assert "__URL_WEIGHT__" not in page and "__TWEET_LIMIT__" not in page
    # and the same URL rule on both sides
    assert r"const URL_RE = /https?:\/\/\S+/g;" in page


def test_vod_age_is_unknown_rather_than_guessed():
    """An undatable VOD keeps its link.

    Guessing an age would hide links that still work, which is the worse
    failure: a dead link costs a click, a hidden live one costs the only way
    to hear the words before posting them.
    """
    assert render_deck.vod_age_days({"vodUrl": "https://www.twitch.tv/videos/0"}) is None
    assert render_deck.vod_age_days({}) is None


def test_a_known_vod_is_aged_from_its_publish_time():
    import json as _json
    from pathlib import Path as _Path
    dates = _json.loads(
        (_Path(render_deck.__file__).with_name("vod_dates.json")).read_text(encoding="utf-8"))
    url, entry = next(iter(dates.items()))
    stamp = entry["timestamp"] if isinstance(entry, dict) else entry
    age = render_deck.vod_age_days({"vodUrl": url}, now=stamp + 86400 * 3)
    assert abs(age - 3) < 0.01


def test_the_length_note_is_dropped():
    """George: over 280 is not a fault, the quote being right is.

    On his deck of 8 November this was 29 of 198 notes — a seventh of
    everything the deck had to say, about the one thing he had just said he
    did not care about.
    """
    card = dict(CARDS[0], verify=[
        "120 character(s) OVER the 280 limit (400 as X counts them)",
        "'Super' is not in roster.json — confirm it is a real name",
    ])
    labels = [n["label"] for n in render_deck.classify_notes(card)]
    assert labels == ["'Super' is not in roster.json"]


def test_a_news_match_is_an_aside_not_a_flag():
    """Five of seven LOUD flags were the news matcher hitting "nobody".

    Nothing is dropped — a note nobody sees is this codebase's recurring
    defect — but a story match is not a reason to distrust the card, so it
    does not sit at the top in red.
    """
    card = dict(CARDS[0],
                _warnings=["🔥 NEWS — nobody: the desk is covering this now (matched 'nobody')",
                           "voice unverified — two speakers in the clip"])
    kinds = {n["kind"] for n in render_deck.classify_notes(card)}
    assert "aside" in kinds and "flag" in kinds


# ── note bands and short labels ────────────────────────────────────────────
#
# George, 9 November, on a note repeated down seventeen cards: "'NAME THE
# SUBJECT — lead-in says a player/a team and names nobody; the name is usually
# in the question being answered (this also costs the card its second photo)'
# — stuff like this is pointless." The note is not pointless; its length is.
# And counting every note as unresolved made 133 of 140 cards look blocked when
# 23 of them had nothing to decide at all.

def test_a_legal_risk_is_not_the_same_weight_as_a_group_photo():
    """ACCUSATION arrived as an ordinary 'check' and rendered like a caption."""
    assert render_deck.note_band(
        "ACCUSATION — unproven claim of wrongdoing; verify or drop", "check") == "stop"
    assert render_deck.note_band(
        "54829922041 is a GROUP shot — check the right person is centred",
        "photo") == "info"
    assert render_deck.note_band(
        "co-stream: nothing in the audio proves this is the streamer", "check") == "stop"


def test_the_setup_notes_keep_the_thing_that_is_missing():
    """Three notes that look like one family and are not.

    NAME THE SUBJECT is a generic nudge. The other two name the exact thing the
    reader will not understand, and that is the most common real problem in a
    deck — 92 of 140 cards on 9 November.
    """
    assert render_deck.note_label(
        "NEEDS SETUP TO POST: Who Jordan is, and which five players he means"
    ).startswith("needs setup: Who Jordan is")
    assert render_deck.note_band(
        "NEEDS SETUP TO POST: Who Jordan is", "check") == "decide"
    assert render_deck.note_label(
        "SUBJECT ONLY IN THE LEAD-IN: 'they' refers to something the quote never names"
    ) == "'they' never named"
    assert render_deck.note_label("NAME THE SUBJECT — lead-in says 'a player'") == "subject unnamed"
    assert render_deck.note_band("NAME THE SUBJECT — lead-in says 'a player'", "check") == "info"


def test_a_recurring_note_gets_three_words():
    cases = {
        "STITCHED FROM 3 TAKES 42s apart — one stretch of speech": "stitched from 3 takes",
        "'Jimmy' is not in roster.json — confirm it is a real name": "unknown name: Jimmy",
        "this quote asks a question and then answers it — on a stream": "Q&A — check who asked",
        "second image is d00mbr0s, the subject of the quote": "2nd photo: d00mbr0s",
        "no photo of Subroza found on any account": "no photo: Subroza",
        "3 unused speaker shoot(s) left": "photos about to repeat",
    }
    for full, short in cases.items():
        assert render_deck.note_label(full) == short, full


def test_the_over_280_note_never_reaches_a_card():
    """Standing instruction: over 280 characters is not a problem.

    It was 68 of 441 notes on the 9 November deck — a seventh of everything the
    deck had to say, about the one thing he had said he does not care about.
    """
    card = {"verify": ["24 character(s) OVER the 280 limit (304 as X counts them)"],
            "_warnings": [], "imageWarnings": []}
    assert render_deck.classify_notes(card) == []


def test_every_note_carries_a_band_and_a_short_form():
    card = {"verify": ["no checkable claim and no stated view — check it is worth a card"],
            "_warnings": ["name repaired: valorant -> VALORANT"],
            "imageWarnings": ["second image is TenZ, the subject of the quote"]}
    notes = render_deck.classify_notes(card)
    assert len(notes) == 3
    for note in notes:
        assert note["band"] in ("stop", "decide", "info"), note
        assert note["short"], note
        assert len(note["short"]) <= 70, note


# ── the speaker field is a name, not a sentence about a name ───────────────

def _payload_for(cards):
    import json as _json
    html = render_deck.build(cards, with_downloads=False)
    i = html.index("const CARDS = ")
    j = html.index("[", i)
    depth, k, instr, esc = 0, j, False, False
    while k < len(html):
        ch = html[k]
        if instr:
            if esc: esc = False
            elif ch == "\\": esc = True
            elif ch == '"': instr = False
        else:
            if ch == '"': instr = True
            elif ch == "[": depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0: break
        k += 1
    return _json.loads(html[j:k + 1].replace("<\\/", "</"), strict=False)


def _card(**kw):
    base = {"tweetDraft": "🎙️ sideshow 🇬🇧 on the roster:\n\n\"Something.\"",
            "leadIn": "the roster", "_streamer": "sideshow", "images": [],
            "shelfLife": "days", "vodUrl": "https://www.twitch.tv/videos/1",
            "startSeconds": 10, "verify": [], "_warnings": []}
    base.update(kw)
    return base


def test_one_person_is_one_name_however_the_voice_was_judged():
    """George, 9 November: "fix the speaker name bug so sideshow stream
    doesn't split".

    The field used to carry " stream" when the voice was unverified — a hedge
    meaning "this came off his stream, we are not claiming he said it". Right
    intention, wrong mechanism: the hedge went inside the identity, so one
    person arrived under two names and a deck of 140 cards reported 17
    streamers where there were 11.
    """
    cards = _payload_for([_card(), _card(voiceUnverified=True)])
    assert [c["speaker"] for c in cards] == ["sideshow", "sideshow"]
    assert len({c["speaker"] for c in cards}) == 1


def test_withholding_the_byline_is_what_protects_the_held_card():
    """Four signals carried that hedge and only one corrupted the name.

    The card TEXT has its byline replaced outright, which is the real
    safeguard; the flag draws a VOICE HOLD tag beside the name and disables
    the card's Copy button. Removing the string suffix costs none of that.
    """
    held, = _payload_for([_card(voiceUnverified=True)])
    assert held["voiceHold"] is True
    assert "UNVERIFIED SPEAKER" in held["text"]
    assert "🎙️ sideshow" not in held["text"]
    # The lead-in survives, so the card can still be judged.
    assert "on the roster" in held["text"]


def test_the_deck_has_one_field_for_who_is_speaking():
    """`streamer` existed only because `speaker` was unreliable. Two fields
    for one fact is how the dashboard came to group on the wrong one."""
    card, = _payload_for([_card()])
    assert "streamer" not in card
    assert card["speaker"] == "sideshow"


def test_a_held_card_bands_stop_whoever_wrote_the_warning():
    """The flag decides the band, not the wording of the note.

    Two code paths strip a byline. attribution.py says "voice unverified",
    which _STOP matches. collect_batches.mark_cross_stream_shared_audio says
    the quote is "also in <someone>'s VOD", which matches neither list — so on
    the 9 November deck that card banded info, dropped out of the held filter
    and the held count, and rendered without a flag line.

    It was the one hold of six that was right: florescent and yayster were in
    the same party, so the same words are in both VODs and neither byline is
    safe. The quietest card was the dangerous one.
    """
    from render_deck import classify_notes
    cross = "this line is also in yayster's VOD — same audio, shared party"
    loose = classify_notes({"_warnings": [cross], "voiceUnverified": False})
    assert loose[0]["band"] == "info"          # prose alone says nothing
    held = classify_notes({"_warnings": [cross], "voiceUnverified": True})
    assert held[0]["band"] == "stop"           # the flag does


def test_the_flag_does_not_promote_photo_or_check_notes():
    """Only the warning that caused the hold gets promoted.

    A held card still carries ordinary photo facts ("second image is TenZ").
    Shouting those too would put the card back where it started: everything
    loud, so nothing is.
    """
    from render_deck import classify_notes
    out = classify_notes({
        "voiceUnverified": True,
        "_warnings": ["voice unverified — co-stream"],
        "imageWarnings": ["second image is TenZ, the subject of the quote"],
    })
    bands = {n["kind"]: n["band"] for n in out}
    assert bands["flag"] == "stop"
    assert bands["photo"] == "info"


# ----------------------------------------------------- youtube source length

def test_youtube_duration_comes_from_the_inbox_the_mac_fills(tmp_path, monkeypatch):
    """youtube_inbox.py already writes the length beside the audio.

    So the deck does not need to fetch anything to know whether a link can
    land — it reads a number the desk recorded when it downloaded the clip.
    """
    import render_deck
    inbox = tmp_path / "youtube" / "ValoCook"
    inbox.mkdir(parents=True)
    (inbox / "z0VAuqkWgW8.json").write_text(json.dumps(
        {"id": "z0VAuqkWgW8", "seconds": 595, "title": "Boaster Opens Up"}))
    monkeypatch.setenv("VQD_YOUTUBE_INBOX", str(tmp_path / "youtube"))
    render_deck._youtube_durations.cache_clear()
    try:
        assert render_deck._youtube_durations() == {"z0VAuqkWgW8": 595}
    finally:
        render_deck._youtube_durations.cache_clear()


def test_a_link_inside_its_video_is_not_flagged(tmp_path, monkeypatch):
    """The real Boaster card: 8:20 into a 9:55 video. It lands.

    I reported this one broken on 9 November because a browser read a pre-roll
    AD's duration as the video's and returned 20 seconds. The metadata on disk
    said 595 the whole time. Measuring in a browser was the mistake; this test
    is the cheaper check.
    """
    import render_deck
    inbox = tmp_path / "youtube" / "ValoCook"
    inbox.mkdir(parents=True)
    (inbox / "z0VAuqkWgW8.json").write_text(json.dumps({"id": "z0VAuqkWgW8", "seconds": 595}))
    monkeypatch.setenv("VQD_YOUTUBE_INBOX", str(tmp_path / "youtube"))
    render_deck._youtube_durations.cache_clear()
    try:
        card = {"vodUrl": "https://www.youtube.com/watch?v=z0VAuqkWgW8",
                "startSeconds": 500}
        assert render_deck.youtube_overrun(card) is None
    finally:
        render_deck._youtube_durations.cache_clear()


def test_an_offset_past_the_end_is_reported(tmp_path, monkeypatch):
    """A stored id that is a Short rather than the full piece.

    The audio the quote was cut from ran ten minutes; the id saved beside it
    points at a 20-second clip. Nothing about the URL looks wrong, and before
    this the deck offered it as a confident link.
    """
    import render_deck
    inbox = tmp_path / "youtube" / "ValoCook"
    inbox.mkdir(parents=True)
    (inbox / "shortvid123.json").write_text(json.dumps({"id": "shortvid123", "seconds": 20}))
    monkeypatch.setenv("VQD_YOUTUBE_INBOX", str(tmp_path / "youtube"))
    render_deck._youtube_durations.cache_clear()
    try:
        card = {"vodUrl": "https://www.youtube.com/watch?v=shortvid123",
                "startSeconds": 500}
        assert render_deck.youtube_overrun(card) == (500, 20)
    finally:
        render_deck._youtube_durations.cache_clear()


def test_an_unknown_length_keeps_the_link(monkeypatch):
    """No inbox mounted means no opinion, the same as an undatable Twitch VOD.

    Hiding a working link is worse than showing one that turns out to be
    wrong, because the editor loses the card either way but only the first
    failure is invisible.
    """
    import render_deck
    monkeypatch.delenv("VQD_YOUTUBE_INBOX", raising=False)
    render_deck._youtube_durations.cache_clear()
    try:
        card = {"vodUrl": "https://www.youtube.com/watch?v=whatever123",
                "startSeconds": 99999}
        assert render_deck.youtube_overrun(card) is None
        assert render_deck.youtube_overrun(
            {"vodUrl": "https://www.twitch.tv/videos/123", "startSeconds": 5}) is None
    finally:
        render_deck._youtube_durations.cache_clear()


def test_the_deck_renders_a_wrong_source_state(page):
    """A YouTube link past the end gets its own state, not a dead-VOD label.

    "VOD expired" would be a lie: the video is fine, the stored id is wrong.
    """
    assert "WRONG SOURCE" in page
    assert "card.vodSeconds" in page


# ------------------------------------------------------ the cards as data

def test_the_deck_can_emit_its_cards_as_json(tmp_path):
    """The payload has always existed and has always been thrown away.

    build() constructs exactly this list and json.dumps's it straight into the
    page. Until now the rendered HTML was the only record of what the desk
    published, which is why live_watch.rendered_deck_counts regex-scrapes
    data-review-card="1" back out of the finished page to count its own cards.
    """
    from render_deck import card_payload
    cards = [_card(tweetDraft="first quote", verbatimQuote="first"),
             _card(tweetDraft="second quote", verbatimQuote="second")]
    payload = card_payload(cards)
    assert [c["n"] for c in payload] == [1, 2]
    assert payload[0]["text"] == "first quote"
    assert payload[1]["text"] == "second quote"
    # card_id hashes vodUrl|startSeconds|verbatimQuote, so the id is the quote's
    # identity rather than its position — a board can index on it across days.
    # Measured on the 9 November deck: 140 cards, 140 distinct ids.
    assert payload[0]["id"] != payload[1]["id"]


def test_the_json_carries_no_image_bytes(tmp_path):
    """99.7% of a deck's bytes are base64 photos — 118 MB for 143 cards.

    A board wants the words and a URL. Shipping the pixels in the data file
    would make it as unusable as the page it replaces.
    """
    import json as _json
    import subprocess, sys as _sys
    from pathlib import Path as _P
    batch = tmp_path / "b.json"
    batch.write_text(_json.dumps({"quotes": [
        {"tweetDraft": "a quote", "_streamer": "someone", "vodUrl": "",
         "startSeconds": 0, "images": [], "verify": [], "_warnings": []}]}))
    out_html, out_json = tmp_path / "d.html", tmp_path / "d.json"
    proc = subprocess.run(
        [_sys.executable, str(_P(__file__).parent / "render_deck.py"), str(batch),
         "--out", str(out_html), "--emit-json", str(out_json)],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    data = _json.loads(out_json.read_text())
    assert data["count"] == 1
    assert "thumbs" not in data["cards"][0] and "files" not in data["cards"][0]
    # and the page still renders normally
    assert out_html.is_file() and out_html.stat().st_size > 0


def test_the_json_is_taken_after_the_filters_not_before(tmp_path):
    """It must describe what SHIPPED, not the enriched upper bound.

    render_deck applies --only-complete, --max-age-days and the held-cards
    reorder, none of which the enriched batch knows about. On 3 September a
    count taken from the batch said 2 while the renderer had dropped both, and
    the "never open an empty deck" guard opened a blank page.
    """
    import inspect
    from render_deck import main
    src = inspect.getsource(main)
    emit = src.index("args.emit_json")
    assert src.index("drop_stale") < emit, "emit must follow the stale filter"
    assert src.index("voiceUnverified") < emit, "emit must follow the reorder"


# ------------------------------------------------- when the source went up

def test_the_deck_says_when_a_clip_was_uploaded(tmp_path, monkeypatch):
    """The Quote Desk keeps a YouTube card for three days from its upload.

    A YouTube card has no closing "[Source, Mon DD]" line, so without this
    field the desk had no date for any of the 57 YouTube cards on 14 Nov 2026
    and dropped them all the next morning.
    """
    from render_deck import card_payload
    monkeypatch.delenv("VQD_YOUTUBE_INBOX", raising=False)
    render_deck._inbox_uploads.cache_clear()
    try:
        payload = card_payload([
            _card(vodUrl="https://www.youtube.com/watch?v=wkcNt9ArJRc",
                  sourceKind="clip", clipUploaded="2026-11-13"),
            _card()])
    finally:
        render_deck._inbox_uploads.cache_clear()
    assert payload[0]["uploaded"] == "2026-11-13"
    assert payload[1]["uploaded"] == ""


def test_a_card_cut_before_the_stamp_reads_its_date_from_the_inbox(tmp_path, monkeypatch):
    inbox = tmp_path / "youtube"
    (inbox / "ValoCook").mkdir(parents=True)
    (inbox / "ValoCook" / "wkcNt9ArJRc.json").write_text(json.dumps(
        {"id": "wkcNt9ArJRc", "uploadDate": "20261113", "seconds": 300}))
    (inbox / "twitchclips-gofns").mkdir()
    (inbox / "twitchclips-gofns" / "twitchclips-Abc.json").write_text(json.dumps(
        {"id": "twitchclips-Abc", "uploadDate": "20261112",
         "url": "https://www.twitch.tv/gofns/clip/Abc"}))
    (inbox / "ValoCook" / "broken.json").write_text("{")
    monkeypatch.setenv("VQD_YOUTUBE_INBOX", str(inbox))
    render_deck._inbox_uploads.cache_clear()
    try:
        assert render_deck.upload_date(
            {"vodUrl": "https://www.youtube.com/watch?v=wkcNt9ArJRc"}) == "2026-11-13"
        assert render_deck.upload_date(
            {"vodUrl": "https://www.twitch.tv/gofns/clip/Abc"}) == "2026-11-12"
        assert render_deck.upload_date(
            {"vodUrl": "https://www.youtube.com/watch?v=zzzzzzzzzzz"}) == ""
        # The stamp on the card wins over the inbox.
        assert render_deck.upload_date(
            {"vodUrl": "https://www.youtube.com/watch?v=wkcNt9ArJRc",
             "clipUploaded": "2026-11-12"}) == "2026-11-12"
    finally:
        render_deck._inbox_uploads.cache_clear()


def test_the_desk_is_told_which_cards_are_voice_doubts():
    """8 Dec 2026: the Quote Desk takes the deck in turns by streamer, and a card
    the standalone check judged a voice doubt must stay below every postable card
    there too. Only voiceUnverified ever reached the page, so the desk could not
    tell a model-judged doubt from a clean card."""
    clean, doubt = _payload_for([_card(_standalone="stands_alone"), _card(_standalone="voice_doubt")])
    assert clean["standalone"] == "stands_alone"
    assert doubt["standalone"] == "voice_doubt"
    assert doubt["voiceHold"] is False
