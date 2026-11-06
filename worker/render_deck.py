#!/usr/bin/env python3
"""Render every card as one scrollable review page for the chat.

    python worker/render_deck.py /tmp/v3-clean.json --out deck.html --only-complete

Delivered as an INLINE widget (`::preview{file="deck.html"}`), not through the
preview pane. That matters: `window.hermes.send` — the bridge the buttons use
to talk back — only exists for inline widgets. Opened in the preview pane the
buttons are silently dead, which is exactly how the first version shipped.

Every button therefore does three things, in this order:

  1. changes its own appearance immediately, so a click is visibly registered
     even if everything downstream fails;
  2. sends the prompt through whichever bridge is present;
  3. if no bridge is present, says so on the card and offers the text to copy,
     rather than doing nothing quietly.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from tweet_compose import (  # noqa: E402
    TWEET_LIMIT, URL_WEIGHT, _URL, card_id, weighted_length,
)


def cut_index(text: str, limit: int = TWEET_LIMIT) -> int | None:
    """Where `text` crosses X's limit, as an index into `text` itself.

    Everything from this index on is what has to go. None when it fits.

    Telling George a card is "over by 36" leaves him counting backwards from
    the end to find out which 36 characters, and he has been doing that by
    hand on roughly half the deck. The deck can just show him.

    A URL costs X 23 characters however long it is, so the walk steps over a
    whole URL at once; counting it character by character would put the mark
    in the wrong place on any card carrying a link.
    """
    cost = 0
    position = 0
    for match in _URL.finditer(text):
        for index in range(position, match.start()):
            cost += 1
            if cost > limit:
                return index
        cost += URL_WEIGHT
        if cost > limit:
            return match.start()
        position = match.end()
    for index in range(position, len(text)):
        cost += 1
        if cost > limit:
            return index
    return None

THUMB_WIDTH = 320        # px; shown at ~290, so sharp without upscaling


def thumbnail_data_uri(path: str, width: int = THUMB_WIDTH) -> str:
    """A small JPEG copy inlined into the page.

    Inlined rather than linked because the widget renders from a different
    origin than the image files, and a broken thumbnail in a review tool means
    approving something you did not actually see.
    """
    try:
        from PIL import Image
    except ImportError:
        return ""
    try:
        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((width, width * 2), Image.LANCZOS)
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=74, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()
    except Exception:  # noqa: BLE001 - a missing thumb must not kill the deck
        return ""


def full_image_data_uri(path: str) -> str:
    """The full-size 5:7 card image, inlined so it can be downloaded.

    X cannot be handed an image by URL, so the operator has to drop a real file
    into the composer. A data URI on a download link produces that file with
    one click and works from a file:// page, where a file:// href does not.
    """
    try:
        with open(path, "rb") as handle:
            return "data:image/jpeg;base64," + base64.b64encode(handle.read()).decode()
    except OSError:
        return ""



# "name repaired: leviathan -> Leviatán" and "team casing: Loud -> LOUD" are
# corrections the desk ALREADY applied. They arrive in the same list as the
# attribution verdict, and the deck drew all of them as amber warnings, so a
# changelog line looked exactly like "this may not be the streamer".
_ALREADY_FIXED = re.compile(r"^(name repaired|team casing|spelling)\s*:", re.I)


def classify_notes(card: dict) -> list[dict]:
    """Every note the card carries, each labelled with what it actually is.

    Nothing is dropped — a note nobody sees is the defect this codebase keeps
    relearning — but they are four different kinds of thing and the deck used
    to render them identically:

      flag   something the desk could not settle. Loudest. _warnings defaults
             here, so an unrecognised note is never quietly demoted.
      check  an editorial question for a human: a name off the roster, an
             unnamed subject, a superlative to verify.
      photo  facts about the images. Mostly "second image is X", which is
             information rather than a warning.
      fixed  a correction already made. A record, not a question.

    `label` is the part before the em dash, which is what the deck shows; the
    full text is one click away.
    """
    out: list[dict] = []
    for kind, notes in (("check", card.get("verify")),
                        ("photo", card.get("imageWarnings")),
                        ("flag", card.get("_warnings"))):
        for note in notes or []:
            text = str(note).strip()
            if not text:
                continue
            settled = "fixed" if (kind == "flag" and _ALREADY_FIXED.match(text)) else kind
            head, _, rest = text.partition(" — ")
            out.append({"kind": settled, "label": head.strip(),
                        "rest": rest.strip(), "full": text})
    return out


def build(cards: list[dict], thumb_width: int = THUMB_WIDTH,
          with_downloads: bool = False) -> str:
    payload = []
    for index, card in enumerate(cards, 1):
        images = card.get("images", [])
        text = card.get("tweetDraft", "")
        voice_hold = bool(card.get("voiceUnverified"))
        if voice_hold:
            # Never display an uncertain voice under a person's byline. Keep the
            # source stream in metadata and the original draft in the enriched
            # JSON for audit, but the review surface must not repeat the claim.
            #
            # Only the NAME is withheld. Replacing the whole header line threw
            # away the topic with it, so a held card read "🎙️ UNVERIFIED
            # SPEAKER:" above "These last two games have been so bad" and
            # looked like a broken card with no context — George, 20
            # September: "the quotes are missing context sometimes". The
            # lead-in is the desk's own sentence, not a claim about who spoke,
            # so it stays and the card can still be judged.
            lead = (card.get("leadIn") or "").strip()
            replacement = ("🎙️ UNVERIFIED SPEAKER on " + lead + ":") if lead \
                else "🎙️ UNVERIFIED SPEAKER:"
            text = re.sub(r"^🎙️[^\n]*?:", replacement, text, count=1)
        payload.append({
            "n": index,
            "id": card_id(card),
            "text": text,
            "chars": weighted_length(text),
            # Over the limit is a PROPERTY OF THE DECK, not of one card. The
            # per-card note (editorial.py, "OVER the ... limit") says how far;
            # this lets the page say how many, and lets George read the live
            # cards as one block. 34 of his 72 cards on 4 November were dead.
            "over": max(0, weighted_length(text) - 280),
            # The index the overflow starts at, so the page can mark the exact
            # characters to delete instead of only naming a number.
            # NOT "cutAt": a card already carries that, as the ISO timestamp a
            # clip was cut at, which card_age_days reads to age clip cards.
            "overFrom": cut_index(text),
            "speaker": ((card.get("_streamer", "") + " stream")
                        if voice_hold else card.get("_streamer", "")),
            "shelf": card.get("shelfLife", ""),
            "about": card.get("aboutTeam", ""),
            "vod": card.get("vodUrl", ""),
            "at": int(card.get("startSeconds") or 0),
            "voiceHold": bool(card.get("voiceUnverified")),
            "nameUnverified": bool(card.get("nameUnverified")),
            # _warnings carries the attribution verdict. It was being set on
            # the card and never rendered, so ten sliggy cards that the desk
            # had ALREADY flagged as possibly-not-the-streamer looked clean in
            # the deck and went out under his byline. A warning nobody sees is
            # not a warning.
            "notes": classify_notes(card),
            # For grouping and sorting. `speaker` is withheld on a held card,
            # so it cannot be the grouping key; the SOURCE stream is not a
            # claim about who spoke and is safe to group by.
            "streamer": card.get("_streamer", ""),
            "score": float(card.get("_score") or 0.0),
            "thumbs": [thumbnail_data_uri(i["path"], thumb_width) for i in images],
            "subjects": [i.get("subject", "") for i in images],
            # Full-size files for the operator to attach to the tweet. Only
            # inlined on request: they are ~250 KB each and would triple a
            # 67-card review deck for no benefit while merely reviewing.
            "files": ([full_image_data_uri(i["path"]) for i in images]
                      if with_downloads else []),
            "names": [Path(i["path"]).name for i in images],
        })

    # A literal "</script>" anywhere in the data ends the script block early
    # and breaks the page — the browser does not care that it is inside a JSON
    # string. Quotes are speech and can contain anything, so the sequence is
    # escaped at the JSON level, where it stays valid JSON and decodes back to
    # the original text.
    blob = json.dumps(payload, ensure_ascii=False)
    blob = blob.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    html = (TEMPLATE.replace("__CARDS__", blob)
            .replace("__URL_WEIGHT__", str(URL_WEIGHT))
            .replace("__TWEET_LIMIT__", str(TWEET_LIMIT)))

    # Cards are built by JavaScript into an empty <div id="deck">, which works
    # in a browser and renders a blank box anywhere scripts are sandboxed —
    # the chat preview frame, for one. Writing the same cards as real markup
    # inside that div means the page shows something before a line of script
    # runs; render() replaces it on load where scripts DO run, so the
    # interactive filters and buttons are unchanged.
    # count=1. Without it, any other occurrence of the same literal anywhere
    # in the template — a CSS comment explaining this very contract, in the
    # case that caught it — gets its own copy of every card, and
    # rendered_deck_counts then reports twice the real number.
    return html.replace('<div id="deck"></div>',
                        '<div id="deck">' + static_cards(payload) + "</div>", 1)


def static_cards(payload: list[dict]) -> str:
    """The deck as plain HTML, for when scripts do not run.

    Thumbnails are NOT repeated here. Every image is already in the JSON blob
    below, and inlining them twice took the file from 2.6 MB to 5.2 MB for a
    fallback that only shows when scripts are blocked. The fallback carries
    the words — which is what a review needs — and the built cards carry the
    pictures.
    """
    from html import escape

    out = []
    for card in payload:
        notes = "".join(
            f'<div class="note">{escape(str(note["full"]))}</div>'
            for note in card["notes"])
        subjects = ", ".join(s for s in card["subjects"] if s)
        shots = (f'<div class="shots-note">{len(card["thumbs"])} images'
                 f'{" · " + escape(subjects) if subjects else ""}</div>')
        body = escape(card["text"]).replace("\n", "<br>")
        hold = ('<b class="voice-hold-tag">VOICE HOLD</b>'
                if card["voiceHold"] else "")
        name_check = ('<b class="name-check-tag">NAME CHECK</b>'
                      if card["nameUnverified"] else "")
        classes = ["card"]
        if card["voiceHold"]:
            classes.append("voice-hold")
        if card["nameUnverified"]:
            classes.append("name-check")
        card_class = " ".join(classes)
        out.append(
            f'<div data-review-card="1" class="{card_class}"><div class="meta">'
            f'<b>{card["n"]}</b> · {escape(card["speaker"])} · '
            f'{escape(card["shelf"])} · {card["chars"]} chars'
            f'{" · OVER by " + str(card["over"]) if card["over"] else ""} '
            f'{hold}{name_check}</div>'
            f'{shots}<div class="text">{body}</div>{notes}</div>')
    return "".join(out)


TEMPLATE = r"""<!doctype html>
<meta charset="utf-8">
<!-- Without this a phone and a narrow chat pane lay the deck out at the 980px
     default viewport and scale the result down, so every card was rendered at
     desktop width and then shrunk to illegibility rather than reflowing. -->
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  /* Layout: a feed of posts, not a table of fields. One centred column at the
     measure of a tweet, the draft set exactly as it will go out, and the two
     5:7 photographs beneath it at the size they are actually judged at.

     A card that is fine is plain text on the page. Only a card with something
     wrong gets a box and a tint, so the eye lands on the problems instead of
     travelling down sixty identical rectangles.

     Colour is the game's own: ink, paper and #FF4655. Paper-on-ink is the
     primary button, which is what VALORANT's own UI does, and it leaves red
     free to mean nothing but stop. */
  :root {
    --ink:    #0e1620;
    --raised: #141d27;
    --sunken: #0a111a;
    --line:   #223040;
    --paper:  #ece8e1;
    --dim:    #8a96a3;
    --red:    #ff4655;
    --gold:   #e0a93b;
    --green:  #46c98b;
    color-scheme: dark;
  }
  @media (prefers-color-scheme: light) {
    :root {
      --ink:    #f5f3ee;
      --raised: #fffdf9;
      --sunken: #e7e4dd;
      --line:   #d8d3c8;
      --paper:  #15202b;
      --dim:    #5f6b78;
      --red:    #c4303d;
      --gold:   #8a6412;
      --green:  #1c7a53;
      color-scheme: light;
    }
  }

  * { box-sizing: border-box; }
  body { margin: 0; background: var(--ink); color: var(--paper);
         font: 15px/1.5 var(--font, ui-sans-serif, system-ui, sans-serif); }
  /* #deck is styled here rather than being given the wrap class, because
     build() finds the empty deck container by its exact opening tag to inject
     the no-script cards. A class on that tag silently skipped the injection
     and the deck simply had no fallback. This comment deliberately does not
     spell the tag out: when it did, the replace matched the comment too and
     every card was injected twice. */
  .wrap, #deck { max-width: 660px; margin-inline: auto; padding-inline: 20px; }

  /* ── header ─────────────────────────────────────────────────────────── */
  .bar { position: sticky; top: 0; z-index: 5; background: var(--ink);
         border-bottom: 1px solid var(--line); }
  .bar .wrap { padding-block: 12px 10px; }
  .bar-top { display: flex; align-items: baseline; gap: 12px; }
  .mark { font-size: 12px; font-weight: 700; letter-spacing: .13em;
          text-transform: uppercase; color: var(--dim); }
  .tally { font-size: 13px; color: var(--dim); font-variant-numeric: tabular-nums; }
  .tally b { color: var(--paper); font-weight: 650; }
  .tally .bad { color: var(--red); }
  .keys { margin-left: auto; font-size: 11px; color: var(--dim); }

  .filters { display: flex; gap: 14px; flex-wrap: wrap; margin-top: 9px; }
  .filter { font: inherit; font-size: 12.5px; padding: 0 0 3px; cursor: pointer;
            border: 0; border-bottom: 2px solid transparent; background: none;
            color: var(--dim); }
  .filter:hover { color: var(--paper); }
  .filter[aria-pressed="true"] { color: var(--paper); border-bottom-color: var(--red); }

  .tools { display: flex; gap: 10px; align-items: center; flex-wrap: wrap;
           margin-top: 10px; font-size: 12.5px; color: var(--dim); }
  .tools label { display: flex; gap: 6px; align-items: center; }
  .tools select, .tools input[type="search"] {
    font: inherit; font-size: 12.5px; color: var(--paper); background: var(--sunken);
    border: 1px solid var(--line); border-radius: 6px; padding: 4px 8px; }
  .tools input[type="search"] { flex: 1 1 150px; min-width: 110px; }
  .tools input[type="checkbox"] { accent-color: var(--red); }

  .group { font-size: 12px; letter-spacing: .1em; text-transform: uppercase;
           color: var(--dim); font-weight: 700; margin: 30px 0 0;
           padding-bottom: 7px; border-bottom: 1px solid var(--line); }

  /* ── one post ───────────────────────────────────────────────────────── */
  .card { padding-block: 26px; border-top: 1px solid var(--line); }
  #deck > .card:first-child, .group + .card { border-top: 0; }
  .card:focus-visible, .card.cursor { outline: 2px solid var(--paper); outline-offset: 6px; }
  .card[data-state="approved"] { opacity: .4; }
  .card[data-state="rejected"] { opacity: .28; }

  /* A clean card is plain. These are not clean, so they are boxed. */
  .card.flagged { background: var(--raised); border-radius: 10px;
                  border: 1px solid var(--line); padding: 20px; margin-block: 14px; }
  .card.over      { border-left: 3px solid var(--red); }
  .card.name-check{ border-left: 3px solid var(--gold); }
  .card.voice-hold{ border-left: 3px solid var(--red);
                    background: color-mix(in srgb, var(--red) 9%, var(--raised)); }

  .meta { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap;
          font-size: 12px; color: var(--dim); margin-bottom: 12px; }
  .meta .n { font-variant-numeric: tabular-nums; font-weight: 700; letter-spacing: .05em; }
  .meta .who { color: var(--paper); font-weight: 650; font-size: 13px; }
  .meta .sep { opacity: .45; }
  .meta .len { margin-left: auto; font-variant-numeric: tabular-nums; }
  .meta .len.bad { color: var(--red); font-weight: 650; }
  .meta .stop  { color: var(--red);  font-weight: 700; letter-spacing: .05em; }
  .meta .check { color: var(--gold); font-weight: 700; letter-spacing: .05em; }
  .meta .edited { color: var(--green); font-weight: 650; }

  /* The draft, exactly as it will be posted. */
  .draft { white-space: pre-wrap; font-size: 17px; line-height: 1.5;
           letter-spacing: -.003em; overflow-wrap: anywhere; }
  /* Where X's limit falls, and everything after it. Naming a number left
     George counting backwards from the end to find the place; this is the
     place. It is not a delete-this instruction — the run reaches the credit
     line, which has to stay — it is how much has to come out of the card. */
  .draft mark { background: color-mix(in srgb, var(--red) 26%, transparent);
                color: inherit; border-bottom: 1px solid var(--red); border-radius: 2px; }
  textarea.edit { width: 100%; font: inherit; font-size: 17px; line-height: 1.5;
                  color: var(--paper); background: var(--sunken);
                  border: 1px solid var(--green); border-radius: 8px;
                  padding: 12px; resize: vertical; }

  /* ── the two selects ────────────────────────────────────────────────── */
  /* Shown at the size a face is actually judged at. They were 108px, which is
     too small to check any of the rules the cropper is held to — closed mouth,
     sharp, the right person. */
  .shots { display: flex; gap: 10px; margin-top: 16px; }
  .shots figure { margin: 0; flex: 1 1 0; min-width: 0; }
  /* contain, not cover.
     The images are ALREADY cropped to exactly 5:7 by hermes_images/crop.py,
     which places the subject deliberately using edge energy and headroom.
     `object-fit: cover` re-crops on top of that — a second, blind, centred
     crop that shaves whatever the first one carefully kept, which is why
     subjects looked off-centre in the deck but correct on disk.
     `contain` shows the cropper's output exactly as saved. */
  .shots img { width: 100%; aspect-ratio: 5/7; object-fit: contain; display: block;
               border-radius: 8px; background: var(--sunken);
               border: 1px solid var(--line); cursor: zoom-in; }
  .shots figcaption { font-size: 11.5px; color: var(--dim); margin-top: 6px;
                      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .shots .none { flex: 1 1 0; aspect-ratio: 5/7; border-radius: 8px; display: grid;
                 place-items: center; font-size: 12px; text-align: center;
                 border: 1px dashed var(--line); color: var(--dim); }
  .photo-notes { margin: 7px 0 0; font-size: 11.5px; color: var(--dim); }

  /* ── notes, by what they actually are ───────────────────────────────── */
  .flagline { margin: 16px 0 0; padding-left: 11px; font-size: 13px;
              color: var(--red); border-left: 2px solid var(--red); }
  .checks { margin: 14px 0 0; padding: 0; list-style: none;
            display: flex; gap: 6px; flex-wrap: wrap; }
  .checks button { font: inherit; font-size: 11.5px; cursor: pointer;
                   border: 1px solid color-mix(in srgb, var(--gold) 45%, transparent);
                   color: var(--gold); background: none;
                   border-radius: 999px; padding: 2px 9px; text-align: left; }
  .checks button:hover { border-color: var(--gold); }
  .checks .rest { display: block; width: 100%; font-size: 12px; color: var(--dim);
                  margin-top: 5px; }
  .fixed { margin-top: 12px; font-size: 11.5px; color: var(--dim); }
  .fixed summary { cursor: pointer; }
  .fixed div { margin-top: 4px; padding-left: 12px; }

  /* ── actions ────────────────────────────────────────────────────────── */
  .row { display: flex; gap: 10px; align-items: center; margin-top: 18px; flex-wrap: wrap; }
  button.act { font: inherit; font-size: 13.5px; padding: 7px 0; cursor: pointer;
               border: 0; background: none; color: var(--dim); }
  button.act:hover { color: var(--paper); }
  /* Paper on ink. One primary action, the one done seventy times a morning. */
  button.go { background: var(--paper); color: var(--ink); font-weight: 650;
              padding: 8px 16px; border-radius: 6px; }
  button.go:hover { background: color-mix(in srgb, var(--paper) 88%, var(--red)); }
  button.no:hover { color: var(--red); }
  button.act[disabled] { cursor: default; opacity: .35; }
  button.act[disabled]:hover { color: var(--dim); }
  .said { font-size: 12.5px; color: var(--green); }
  .said.bad { color: var(--red); }
  a.vod { font-size: 12.5px; color: var(--dim); }
  a.vod:hover { color: var(--paper); }

  .empty { padding: 48px 0; color: var(--dim); }

  /* ── zoom ───────────────────────────────────────────────────────────── */
  .zoom { position: fixed; inset: 0; z-index: 20; display: grid; place-items: center;
          gap: 12px; align-content: center; cursor: zoom-out; padding: 24px;
          background: color-mix(in srgb, var(--ink) 92%, #000); }
  .zoom img { max-width: min(92vw, 560px); max-height: 80vh; width: auto;
              border-radius: 10px; border: 1px solid var(--line); }
  .zoom p { margin: 0; color: var(--paper); font-size: 13px; text-align: center; }

  /* ── the no-script fallback ─────────────────────────────────────────── */
  #deck > .card[data-review-card] { background: var(--raised); border: 1px solid var(--line);
                                    border-radius: 10px; padding: 18px; margin-block: 12px; }
  #deck > .card[data-review-card] .meta { display: block; }
  #deck > .card[data-review-card] .shots-note { font-size: 11.5px; margin-bottom: 10px;
                                                color: var(--dim); }
  #deck > .card[data-review-card] .text { white-space: pre-wrap; line-height: 1.5; }
  #deck > .card[data-review-card] .note { font-size: 12.5px; color: var(--gold); margin-top: 8px; }
  .voice-hold-tag { color: var(--red); font-weight: 700; }
  .name-check-tag { color: var(--gold); font-weight: 700; }

  .fallback { width: 100%; margin-top: 8px; font: 12px ui-monospace, monospace;
              padding: 8px 10px; border-radius: 7px; resize: vertical;
              border: 1px solid var(--line); background: var(--sunken); color: var(--paper); }

  @media (max-width: 560px) {
    .keys { display: none; }
    .draft, textarea.edit { font-size: 16px; }
  }
</style>

<div class="bar">
  <div class="wrap">
    <div class="bar-top">
      <span class="mark">Quote deck</span>
      <span class="tally" id="tally"></span>
      <span class="keys">j k · c copy · e edit · x reject</span>
    </div>
    <div class="filters">
      <button class="filter" id="f-all"  aria-pressed="true">all</button>
      <button class="filter" id="f-todo" aria-pressed="false">undecided</button>
      <button class="filter" id="f-ev"   aria-pressed="false">evergreen</button>
      <button class="filter" id="f-warn" aria-pressed="false">flagged</button>
      <button class="filter" id="f-post" aria-pressed="false">postable</button>
      <button class="filter" id="f-over" aria-pressed="false">over 280</button>
    </div>
    <div class="tools">
      <label>Sort
        <select id="sort">
          <option value="deck">deck order</option>
          <option value="streamer">streamer</option>
          <option value="longest">longest first</option>
          <option value="shortest">shortest first</option>
          <option value="score">desk score</option>
          <option value="flags">most to check</option>
        </select>
      </label>
      <label><input type="checkbox" id="grouped"> group by streamer</label>
      <input type="search" id="find" placeholder="find a word, a player, a team">
    </div>
  </div>
</div>
<div id="deck"></div>

<script>
const CARDS = __CARDS__;
const state = {};                       // id -> 'approved' | 'rejected'
const edits = {};                       // id -> text George has cut by hand
let filter = 'all', sortBy = 'deck', grouped = false, query = '';
let cursor = 0;

/* X's own counting rules, written in by the renderer from tweet_compose, so
   the editor in the page cannot drift from the Python that produced the
   numbers printed beside it. */
const URL_WEIGHT = __URL_WEIGHT__;
const LIMIT = __TWEET_LIMIT__;
const URL_RE = /https?:\/\/\S+/g;       // mirrors _URL in tweet_compose.py

function weighted(text) {
  URL_RE.lastIndex = 0;
  const urls = text.match(URL_RE) || [];
  return text.replace(URL_RE, '').length + URL_WEIGHT * urls.length;
}

/* Mirrors cut_index() in render_deck.py: a URL costs 23 whatever its length,
   so the walk steps over a whole one rather than counting into it. */
function cutIndex(text) {
  let cost = 0, pos = 0, m;
  URL_RE.lastIndex = 0;
  while ((m = URL_RE.exec(text)) !== null) {
    for (let i = pos; i < m.index; i++) { if (++cost > LIMIT) return i; }
    cost += URL_WEIGHT;
    if (cost > LIMIT) return m.index;
    pos = m.index + m[0].length;
  }
  for (let i = pos; i < text.length; i++) { if (++cost > LIMIT) return i; }
  return null;
}

const textOf = card => (card.id in edits) ? edits[card.id] : card.text;
const charsOf = card => (card.id in edits) ? weighted(edits[card.id]) : card.chars;
const overOf  = card => Math.max(0, charsOf(card) - LIMIT);
const cutOf   = card => (card.id in edits) ? cutIndex(edits[card.id]) : card.overFrom;

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g,
    m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]));
}

/* The bridge. Inline widgets get window.hermes; if it is absent the buttons
   must SAY so rather than doing nothing, which is how the first deck shipped
   with dead buttons nobody could diagnose from the page. */
function bridge(prompt) {
  try {
    if (window.hermes && typeof window.hermes.send === 'function') {
      window.hermes.send(prompt); return 'sent';
    }
    if (window.parent && window.parent !== window && window.parent.hermes
        && typeof window.parent.hermes.send === 'function') {
      window.parent.hermes.send(prompt); return 'sent';
    }
  } catch (e) { return 'blocked'; }
  return 'nobridge';
}

function composeOnX(card, host) {
  // No popup, no prefill. X's intent URL did not fill the composer for this
  // operator and the popup route added a blocker to fight, so this button now
  // does only what reliably works: copy the exact text, save both images.
  // The operator opens X themselves and pastes.
  const said = host.querySelector('.said');

  if (card.voiceHold) {
    said.textContent = 'VOICE HOLD — verify the speaker before copying';
    said.className = 'said bad';
    return;
  }

  // Whatever is on screen now, including anything cut by hand.
  const text = textOf(card);
  const ok = (msg) => { said.textContent = msg; said.className = 'said'; };

  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(() => {
      ok(overOf(card)
        ? '⚠ copied, but still ' + overOf(card) + ' over — X will refuse it'
        : '✓ text copied · images saving — paste into X and drag them in');
    }).catch(() => offerManualCopy(card, host));
  } else {
    offerManualCopy(card, host);
  }

  saveImages(card, host, true);
  state[card.id] = 'approved';
  host.dataset.state = 'approved';
  paintTally();
}

function offerManualCopy(card, host) {
  // file:// is not always a secure context, so the clipboard API may be
  // missing. Never fail silently: hand over the exact text, selected.
  const said = host.querySelector('.said');
  if (host.querySelector('.fallback')) return;   // don't stack boxes
  const box = document.createElement('textarea');
  box.className = 'fallback'; box.rows = 6; box.value = textOf(card);
  host.querySelector('.row').after(box);
  box.focus(); box.select();
  said.textContent = '⚠ clipboard blocked — text selected below, press ⌘C';
  said.className = 'said bad';
}

function saveImages(card, host, quiet) {
  const said = host.querySelector('.said');
  if (!card.files || !card.files.length) {
    if (!quiet) {
      said.textContent = '⚠ this deck was built without image downloads';
      said.className = 'said bad';
    }
    return;
  }
  // Chrome drops downloads fired in the same tick — the second image silently
  // never arrived. Stagger them so each is its own event, and the browser's
  // "allow multiple downloads" prompt gets a chance to appear.
  card.files.forEach((data, i) => {
    setTimeout(() => {
      const a = document.createElement('a');
      a.href = data;
      a.download = card.names[i] || ('card' + card.n + '-' + (i + 1) + '.jpg');
      document.body.appendChild(a);
      a.click();
      a.remove();
    }, i * 400);
  });
  if (!quiet) {
    said.textContent = '✓ saving ' + card.files.length + ' image(s) to Downloads';
    said.className = 'said';
  }
}

function decide(card, verdict, host) {
  state[card.id] = verdict;
  const edited = (card.id in edits) && edits[card.id] !== card.text;
  const prompt = verdict === 'approved'
    ? `Approve card ${card.n} (id ${card.id}) from the review deck and compose it as an X draft. Do not post it.`
    : `Reject card ${card.n} (id ${card.id}) from the review deck. Record why it failed so the selection prompt learns from it.`;

  const result = bridge(edited
    ? prompt + `\n\nGeorge cut this card by hand in the deck. Use exactly this text:\n\n${edits[card.id]}`
    : prompt);
  host.dataset.state = verdict;
  host.querySelectorAll('button.act').forEach(b => { b.disabled = true; });

  const said = host.querySelector('.said');
  if (result === 'sent') {
    said.textContent = verdict === 'approved' ? '✓ sent — composing on X' : '✓ rejected';
    said.className = 'said';
  } else {
    // No bridge: never pretend it worked. Offer the text to run by hand.
    said.textContent = '⚠ no chat bridge on this page — copy this to me:';
    said.className = 'said bad';
    const box = document.createElement('textarea');
    box.className = 'fallback'; box.rows = 2; box.value = prompt;
    host.querySelector('.row').after(box);
    box.focus(); box.select();
  }
  paintTally();
}

function paintTally() {
  const yes  = Object.values(state).filter(v => v === 'approved').length;
  const no   = Object.values(state).filter(v => v === 'rejected').length;
  const over = CARDS.filter(c => overOf(c) > 0).length;
  const left = CARDS.length - yes - no;
  document.getElementById('tally').innerHTML =
    `<b>${left}</b> left of ${CARDS.length}`
    + (over ? ` · <span class="bad"><b>${over}</b> over ${LIMIT}</span>` : '')
    + (yes ? ` · <b>${yes}</b> copied` : '')
    + (no ? ` · <b>${no}</b> rejected` : '');
}

/* ── which cards, in what order ──────────────────────────────────────── */
function matchesQuery(card) {
  if (!query) return true;
  const hay = [textOf(card), card.speaker, card.about, card.streamer,
               ...card.notes.map(n => n.full)].join(' ').toLowerCase();
  return hay.includes(query);
}

function visible(card) {
  if (!matchesQuery(card)) return false;
  if (filter === 'todo') return !state[card.id];
  if (filter === 'ev')   return card.shelf === 'evergreen';
  if (filter === 'warn') return card.notes.some(n => n.kind !== 'fixed')
                              || card.voiceHold || card.nameUnverified;
  if (filter === 'post') return !overOf(card);
  if (filter === 'over') return overOf(card) > 0;
  return true;
}

const toCheck = c => c.notes.filter(n => n.kind === 'check' || n.kind === 'flag').length;
const SORTS = {
  streamer: (a, b) => a.streamer.localeCompare(b.streamer) || a.n - b.n,
  longest:  (a, b) => charsOf(b) - charsOf(a),
  shortest: (a, b) => charsOf(a) - charsOf(b),
  score:    (a, b) => b.score - a.score || a.n - b.n,
  flags:    (a, b) => toCheck(b) - toCheck(a) || a.n - b.n,
};

function ordered() {
  const list = CARDS.filter(visible);
  // "deck order" is the order the desk shipped, which already puts what
  // George can actually post first. Only re-sort when he asks.
  const key = grouped ? 'streamer' : sortBy;
  return SORTS[key] ? list.slice().sort(SORTS[key]) : list;
}

/* ── one card ────────────────────────────────────────────────────────── */
function draftHtml(card) {
  const text = textOf(card);
  const cut = cutOf(card);
  if (cut == null) return esc(text);
  return esc(text.slice(0, cut)) + '<mark>' + esc(text.slice(cut)) + '</mark>';
}

function metaHtml(card) {
  const over = overOf(card);
  const edited = (card.id in edits) && edits[card.id] !== card.text;
  return [
    `<span class="n">${String(card.n).padStart(2, '0')}</span>`,
    `<span class="who">${esc(card.speaker || '—')}</span>`,
    card.shelf ? `<span class="sep">·</span><span>${esc(card.shelf)}</span>` : '',
    card.about ? `<span class="sep">·</span><span>about ${esc(card.about)}</span>` : '',
    card.voiceHold ? `<span class="sep">·</span><span class="stop">VOICE HOLD</span>` : '',
    card.nameUnverified ? `<span class="sep">·</span><span class="check">NAME CHECK</span>` : '',
    edited ? `<span class="sep">·</span><span class="edited">edited</span>` : '',
    `<span class="len${over ? ' bad' : ''}">${charsOf(card)}/${LIMIT}`
      + `${over ? ` · ${over} past the limit` : ''}</span>`,
  ].join('');
}

function notesHtml(card) {
  const of = k => card.notes.filter(n => n.kind === k);
  let html = '';
  // Unsettled, and the desk could not decide. Loudest, never collapsed.
  for (const n of of('flag')) html += `<p class="flagline">${esc(n.full)}</p>`;
  // Questions for a human. The label is the part before the em dash; the rest
  // is one click away, because the full sentences were a wall.
  const checks = of('check');
  if (checks.length) {
    html += `<ul class="checks">` + checks.map((n, i) =>
      `<li><button type="button" data-rest="${i}">${esc(n.label)}</button>`
      + (n.rest ? `<span class="rest" hidden>${esc(n.rest)}</span>` : '')
      + `</li>`).join('') + `</ul>`;
  }
  // Already corrected by the desk. A record, not a question.
  const fixed = of('fixed');
  if (fixed.length) {
    html += `<details class="fixed"><summary>${fixed.length} correction`
          + `${fixed.length > 1 ? 's' : ''} already applied</summary>`
          + fixed.map(n => `<div>${esc(n.full)}</div>`).join('') + `</details>`;
  }
  return html;
}

function cardEl(card) {
  const el = document.createElement('article');
  el.className = 'card';
  el.tabIndex = -1;
  el.dataset.id = card.id;
  const over = overOf(card);
  if (card.voiceHold || card.nameUnverified || over > 0) el.classList.add('flagged');
  if (card.voiceHold) el.classList.add('voice-hold');
  if (card.nameUnverified) el.classList.add('name-check');
  if (over > 0) el.classList.add('over');
  if (state[card.id]) el.dataset.state = state[card.id];

  const shots = [0, 1].map(i => card.thumbs[i]
    ? `<figure><img src="${card.thumbs[i]}" alt="${esc(card.subjects[i] || '')}" data-i="${i}">`
      + `<figcaption>${esc(card.subjects[i] || 'subject not recorded')}</figcaption></figure>`
    : `<div class="none">no image</div>`).join('');
  const photoNotes = card.notes.filter(n => n.kind === 'photo');

  const t = card.at;
  const stamp = `${Math.floor(t/3600)}h${String(Math.floor(t%3600/60)).padStart(2,'0')}m`;
  const link = card.vod + (card.vod.includes('youtube') ? '&t=' : '?t=') + t + 's';

  el.innerHTML = `
    <div class="meta">${metaHtml(card)}</div>
    <div class="draft">${draftHtml(card)}</div>
    <div class="shots">${shots}</div>
    ${photoNotes.length ? `<p class="photo-notes">${photoNotes.map(n => esc(n.full)).join(' · ')}</p>` : ''}
    ${notesHtml(card)}
    <div class="row">
      <button class="act go" ${card.voiceHold ? 'disabled' : ''}>Copy + save images</button>
      <button class="act ed">Edit</button>
      <button class="act img">Images only</button>
      <button class="act no">Reject</button>
      <a class="vod" href="${esc(link)}" target="_blank" rel="noopener">VOD @ ${stamp}</a>
      <span class="said"></span>
    </div>`;

  el.querySelector('.go').onclick = () => composeOnX(card, el);
  el.querySelector('.img').onclick = () => saveImages(card, el);
  el.querySelector('.no').onclick = () => decide(card, 'rejected', el);
  el.querySelector('.ed').onclick = () => startEdit(card, el);
  el.querySelectorAll('.shots img').forEach(img => {
    img.onclick = () => openZoom(img.src, card.subjects[Number(img.dataset.i)] || '');
  });
  el.querySelectorAll('.checks button').forEach(b => {
    b.onclick = () => { const r = b.nextElementSibling;
                        if (r) r.hidden = !r.hidden; };
  });
  return el;
}

/* Cutting by hand, in the deck. Half of a recent deck was over the limit and
   the only way to fix one was to paste it into X and cut it there, where the
   warnings and the photographs are not. The copy button sends whatever is
   here, and the card is marked "edited" so an altered draft is never mistaken
   for the desk's own words. */
function startEdit(card, host) {
  if (host.querySelector('textarea.edit')) return;
  const draft = host.querySelector('.draft');
  const box = document.createElement('textarea');
  box.className = 'edit';
  box.value = textOf(card);
  box.rows = Math.max(4, box.value.split('\n').length + 1);
  draft.replaceWith(box);
  const len = host.querySelector('.len');
  const paint = () => {
    const n = weighted(box.value), over = Math.max(0, n - LIMIT);
    len.textContent = `${n}/${LIMIT}${over ? ` · ${over} past the limit` : ''}`;
    len.className = 'len' + (over ? ' bad' : '');
  };
  box.oninput = paint;
  const commit = () => {
    if (box.value === card.text) delete edits[card.id]; else edits[card.id] = box.value;
    const fresh = cardEl(card);
    host.replaceWith(fresh);
    paintTally();
  };
  box.onblur = commit;
  box.onkeydown = (e) => {
    if (e.key === 'Escape') { box.value = textOf(card); box.blur(); }
    e.stopPropagation();          // j/k/c/x are text, not commands, in here
  };
  box.focus();
  paint();
}

function openZoom(src, caption) {
  const box = document.createElement('div');
  box.className = 'zoom';
  box.innerHTML = `<img src="${src}" alt="${esc(caption)}"><p>${esc(caption || 'no subject recorded')}</p>`;
  const shut = () => { box.remove(); document.removeEventListener('keydown', onKey); };
  const onKey = (e) => { if (e.key === 'Escape') shut(); };
  box.onclick = shut;
  document.addEventListener('keydown', onKey);
  document.body.appendChild(box);
}

function render() {
  const deck = document.getElementById('deck');
  deck.textContent = '';
  const shown = ordered();

  if (!shown.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = query ? `Nothing matches “${query}”.` : 'No cards match this filter.';
    deck.appendChild(empty);
    paintTally();
    return;
  }

  let seen = null;
  shown.forEach(card => {
    if (grouped && card.streamer !== seen) {
      seen = card.streamer;
      const n = shown.filter(c => c.streamer === seen).length;
      const head = document.createElement('h2');
      head.className = 'group';
      head.textContent = `${seen || 'unknown stream'} · ${n} card${n > 1 ? 's' : ''}`;
      deck.appendChild(head);
    }
    deck.appendChild(cardEl(card));
  });

  cursor = Math.min(cursor, shown.length - 1);
  paintTally();
}

/* Sixty cards is a lot of scrolling and aiming. j/k walk the deck, c copies
   the card under the cursor, e opens it for cutting and x rejects it. */
function cards() { return Array.from(document.querySelectorAll('#deck > .card')); }

function moveTo(i) {
  const all = cards();
  if (!all.length) return;
  cursor = Math.max(0, Math.min(i, all.length - 1));
  all.forEach(c => c.classList.remove('cursor'));
  const el = all[cursor];
  el.classList.add('cursor');
  el.scrollIntoView({ block: 'center',
                      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches
                        ? 'auto' : 'smooth' });
}

document.addEventListener('keydown', e => {
  const tag = (e.target.tagName || '').toLowerCase();
  if (tag === 'textarea' || tag === 'input' || tag === 'select'
      || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === 'j') { moveTo(cursor + 1); e.preventDefault(); }
  else if (e.key === 'k') { moveTo(cursor - 1); e.preventDefault(); }
  else if (e.key === 'c' || e.key === 'x' || e.key === 'e') {
    const el = cards()[cursor];
    if (!el) return;
    const btn = el.querySelector(e.key === 'c' ? '.go' : e.key === 'x' ? '.no' : '.ed');
    if (btn && !btn.disabled) { btn.click(); el.classList.add('cursor'); }
    e.preventDefault();
  }
});

[['f-all','all'], ['f-todo','todo'], ['f-ev','ev'], ['f-warn','warn'],
 ['f-post','post'], ['f-over','over']].forEach(([id, key]) => {
  document.getElementById(id).onclick = () => {
    filter = key;
    cursor = 0;
    document.querySelectorAll('.filter').forEach(b =>
      b.setAttribute('aria-pressed', String(b.id === id)));
    render();
  };
});

document.getElementById('sort').onchange = (e) => {
  sortBy = e.target.value; cursor = 0; render();
};
document.getElementById('grouped').onchange = (e) => {
  grouped = e.target.checked; cursor = 0; render();
};
let findTimer = 0;
document.getElementById('find').oninput = (e) => {
  clearTimeout(findTimer);
  const value = e.target.value.trim().toLowerCase();
  findTimer = setTimeout(() => { query = value; cursor = 0; render(); }, 140);
};

render();
</script>
"""


# The credit line is the only date a card carries: "[TenZ Stream, Sep 1]".
# Some carry a source note too — "[Romanilly, Pedro Romero interview, Aug 31]".
_CREDIT_DATE = re.compile(r"\[[^\]]*?,\s*([A-Z][a-z]{2})\s+(\d{1,2})\s*\]")


def card_age_days(card: dict, today: date | None = None) -> float | None:
    """How old the card's credit line is, in days. None if unreadable.

    Returns None rather than 0 for an unparseable credit: treating an unknown
    date as fresh is how stale cards ship, and treating it as ancient would
    silently drop cards over a format change.

    A CLIP is aged by when the desk cut it, not by the credit line. The credit
    on a clip card is the clip's UPLOAD date, which is not the date the words
    were said — a channel re-cutting an old stream publishes today. Ageing on
    that dropped 17 of 18 cards from a deck as "stale (2-8d)" when every one
    had been selected the day before, and it would have thrown away good
    quotes on a fact the credit line never claimed to carry.

    The freshness guard exists to stop LAST WEEK'S TAKES shipping as today's.
    For a clip, the honest measure of that is when it entered the desk.
    """
    if card.get("sourceKind") == "clip":
        cut = card.get("cutAt")
        if not cut:
            return None            # unknown: keep it, flagged, per the rule
        try:
            when = datetime.fromisoformat(cut).date()
        except ValueError:
            return None
        return ((today or date.today()) - when).days

    draft = (card.get("tweetDraft") or "").strip()
    if not draft:
        return None
    found = _CREDIT_DATE.search(draft.splitlines()[-1])
    if not found:
        return None
    today = today or date.today()
    try:
        month = datetime.strptime(found.group(1), "%b").month
    except ValueError:
        return None
    day = int(found.group(2))
    # Credits carry no year. Assume the most recent occurrence: a card dated
    # Dec 30 seen on Jan 2 is three days old, not 363 in the future.
    for year in (today.year, today.year - 1):
        try:
            when = date(year, month, day)
        except ValueError:
            continue
        if when <= today:
            return (today - when).days
    return None


def drop_stale(cards: list[dict], max_age_days: float,
               today: date | None = None) -> tuple[list, list]:
    """Split cards into (fresh, [(stale_card, age_days), ...]).

    A quote desk that serves last week's takes as today's is worse than one
    that serves nothing, because the reader cannot tell the difference. The
    first automatic deck carried four Aug 31 ardiis cards into a Sep 2 deck.

    A card whose date cannot be read is KEPT. The date guard exists to catch
    old cards, not to quietly discard cards over a credit-format change.

    max_age_days <= 0 means no limit, matching the CLI default. Without this
    the flag's own default would drop every card in the deck.
    """
    if max_age_days <= 0:
        return list(cards), []
    fresh, stale = [], []
    for card in cards:
        age = card_age_days(card, today)
        if age is not None and age > max_age_days:
            stale.append((card, age))
        else:
            fresh.append(card)
    return fresh, stale


def atomic_write_text(path: Path, content: str) -> None:
    """Publish complete HTML in one rename so readers never see a partial deck."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        tmp_name = ""
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch")
    parser.add_argument("--out", required=True)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--thumb-width", type=int, default=THUMB_WIDTH)
    parser.add_argument("--with-images", action="store_true",
                        help="inline the full-size 5:7 files so the compose "
                             "button can save them for upload to X")
    parser.add_argument("--only-complete", action="store_true",
                        help="only cards that have both images")
    parser.add_argument("--max-age-days", type=float, default=0,
                        help="drop cards whose credit line is older than this "
                             "(0 = no limit). A deck of last week's takes "
                             "reads as today's and the reader cannot tell.")
    args = parser.parse_args()

    data = json.loads(Path(args.batch).read_text(encoding="utf-8"))
    cards = data["quotes"]
    if args.only_complete:
        cards = [c for c in cards if c.get("imagesComplete")]
    if args.max_age_days:
        cards, dropped = drop_stale(cards, args.max_age_days)
        for card, age in dropped:
            print(f"  stale ({age:.0f}d): {card.get('_streamer','?')} — "
                  f"{(card.get('leadIn') or '')[:52]}")
    if args.limit:
        cards = cards[: args.limit]

    # Held cards sink to the bottom. They cannot be copied — the speaker is not
    # proven — so leading with them makes the deck look broken. Nothing is
    # dropped: a human can still rescue one after listening.
    held = [c for c in cards if c.get("voiceUnverified")]
    if held and len(held) < len(cards):
        cards = [c for c in cards if not c.get("voiceUnverified")] + held
        print(f"  {len(held)} card(s) held for an unverified speaker, moved to the end")

    atomic_write_text(
        Path(args.out),
        build(cards, args.thumb_width, with_downloads=args.with_images),
    )
    size = Path(args.out).stat().st_size / 1_000_000
    print(f"wrote {args.out}: {len(cards)} cards, {size:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
