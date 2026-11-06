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

from tweet_compose import card_id, weighted_length  # noqa: E402

THUMB_WIDTH = 230        # px; small enough for 140 of them, big enough to judge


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
            "notes": [*card.get("verify", []),
                      *card.get("imageWarnings", []),
                      *card.get("_warnings", [])],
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
    html = TEMPLATE.replace("__CARDS__", blob)

    # Cards are built by JavaScript into an empty <div id="deck">, which works
    # in a browser and renders a blank box anywhere scripts are sandboxed —
    # the chat preview frame, for one. Writing the same cards as real markup
    # inside that div means the page shows something before a line of script
    # runs; render() replaces it on load where scripts DO run, so the
    # interactive filters and buttons are unchanged.
    return html.replace('<div id="deck"></div>',
                        '<div id="deck">' + static_cards(payload) + "</div>")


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
            f'<div class="note">{escape(str(note))}</div>' for note in card["notes"])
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
  /* Layout: a contact sheet. One row per card — the draft reads as the hero on
     the left, the two 5:7 selects sit beside it at a size where a face can
     actually be judged, and a severity stripe runs down the left edge so a
     broken card is visible before a word is read.

     Colour comes from the chat theme where the chat supplies it
     (--background/--foreground/--card/--border/--muted-foreground), with a
     dark fallback for the same file opened straight from disk. The accent and
     the three semantic colours are ours, because the host has no equivalent,
     and they are redefined for a light host below. */
  :root {
    --bg:       var(--background, #0f1217);
    --surface:  var(--card, #161a21);
    --sunken:   #0b0e12;
    --line:     var(--border, #252b35);
    --fg:       var(--foreground, #e7e9ee);
    --dim:      var(--muted-foreground, #8c93a2);
    --accent:   #5ea9e6;   /* selection, links, focus — never a verdict */
    --ok:       #4fb783;
    --warn:     #e0a85a;
    --stop:     #e05a5a;
    --rail:     transparent;
    color-scheme: dark;
  }
  /* A light host. The chat's own variables still win where it sets them; the
     fallbacks are what the same file uses opened straight from disk, and
     without a light set here that file rendered dark text tokens on a dark
     fallback background no matter the theme. The accent and the three
     semantic colours are darkened to hold their contrast on a pale ground. */
  @media (prefers-color-scheme: light) {
    :root {
      --bg:      var(--background, #f6f7f9);
      --surface: var(--card, #ffffff);
      --sunken:  #eceef2;
      --line:    var(--border, #dde1e8);
      --fg:      var(--foreground, #15181e);
      --dim:     var(--muted-foreground, #5d6472);
      --accent:  #1f6fb2;
      --ok:      #1a7349;
      --warn:    #8a5a0d;
      --stop:    #b23636;
      color-scheme: light;
    }
  }

  * { box-sizing: border-box; }
  body { margin: 0; padding: 0 14px 56px;
         font: 14.5px/1.55 var(--font, ui-sans-serif, system-ui, sans-serif);
         color: var(--fg); background: var(--bg); }

  /* ── status bar ─────────────────────────────────────────────────────── */
  .bar { position: sticky; top: 0; z-index: 5; background: var(--bg);
         border-bottom: 1px solid var(--line); padding: 10px 0 0; margin-bottom: 6px; }
  .bar-top { display: flex; align-items: baseline; gap: 14px; flex-wrap: wrap; }
  .bar h1 { font-size: 13px; letter-spacing: .09em; text-transform: uppercase;
            font-weight: 700; margin: 0; color: var(--dim); }
  .stats { display: flex; gap: 14px; flex-wrap: wrap; align-items: baseline;
           font-variant-numeric: tabular-nums; }
  .stat { display: flex; align-items: baseline; gap: 5px; font-size: 12px; color: var(--dim); }
  .stat b { font-size: 15px; font-weight: 650; color: var(--fg); }
  .stat.is-over b { color: var(--stop); }
  .stat.is-ok b    { color: var(--ok); }
  .keys { margin-left: auto; font-size: 11.5px; color: var(--dim); }
  .keys kbd { font: inherit; font-weight: 650; color: var(--fg);
              border: 1px solid var(--line); border-bottom-width: 2px;
              border-radius: 4px; padding: 0 4px; }

  .progress { height: 3px; border-radius: 2px; background: var(--line);
              margin: 9px 0 0; overflow: hidden; }
  .progress i { display: block; height: 100%; width: 0; background: var(--accent);
                transition: width .18s ease; }
  @media (prefers-reduced-motion: reduce) { .progress i { transition: none; } }

  .filters { display: flex; gap: 6px; flex-wrap: wrap; padding: 9px 0 10px; }
  .filter { font: inherit; font-size: 12px; padding: 3px 11px; border-radius: 999px;
            cursor: pointer; border: 1px solid var(--line);
            background: transparent; color: var(--dim); }
  .filter:hover { color: var(--fg); }
  .filter[aria-pressed="true"] { border-color: var(--accent); color: var(--accent);
                                 background: color-mix(in srgb, var(--accent) 12%, transparent); }

  /* ── card ───────────────────────────────────────────────────────────── */
  .card { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 18px;
          padding: 15px 16px; margin: 10px 0; border-radius: 12px;
          border: 1px solid var(--line); border-left: 3px solid var(--rail);
          background: var(--surface); scroll-margin-top: 112px; }
  .card:focus-visible, .card.cursor { outline: 2px solid var(--accent); outline-offset: 2px; }
  .card[data-state="approved"] { --rail: var(--ok); opacity: .5; }
  .card[data-state="rejected"] { opacity: .32; }
  .card.over      { --rail: var(--stop); }
  .card.name-check{ --rail: var(--warn); }
  .card.voice-hold{ --rail: var(--stop);
                    background: color-mix(in srgb, var(--stop) 7%, var(--surface)); }

  .head { display: flex; gap: 7px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; }
  .num { font-variant-numeric: tabular-nums; font-size: 11px; font-weight: 700;
         letter-spacing: .06em; color: var(--dim); min-width: 22px; }
  .who { font-weight: 650; font-size: 13.5px; }
  .chip { font-size: 11px; line-height: 1.7; padding: 0 8px; border-radius: 999px;
          border: 1px solid var(--line); color: var(--dim); white-space: nowrap; }
  .chip.ev    { border-color: color-mix(in srgb, var(--ok) 55%, transparent); color: var(--ok); }
  .chip.stop, .voice-hold-tag { border-color: var(--stop); color: var(--stop);
                                font-weight: 700; letter-spacing: .05em; }
  .chip.check, .name-check-tag { border-color: var(--warn); color: var(--warn);
                                 font-weight: 700; letter-spacing: .05em; }

  /* The character budget is the single commonest reason a card is dead, so it
     is a gauge rather than another grey pill: the bar fills toward 280 and
     turns red past it. 34 of 72 cards on 4 November were over. */
  .budget { display: flex; align-items: center; gap: 6px; font-size: 11px;
            color: var(--dim); font-variant-numeric: tabular-nums; margin-left: auto; }
  .budget .meter { width: 54px; height: 4px; border-radius: 2px;
                   background: var(--line); overflow: hidden; }
  .budget .meter i { display: block; height: 100%; background: var(--dim); }
  .budget.is-over { color: var(--stop); font-weight: 650; }
  .budget.is-over .meter i { background: var(--stop); }

  /* ── the draft ──────────────────────────────────────────────────────── */
  /* Shown exactly as it will be posted — not a character is added or removed.
     The lead-in and the credit line are only set in a quieter style so the
     words being judged carry the weight. */
  .draft { border-left: 2px solid var(--line); padding-left: 13px; }
  .lead   { margin: 0 0 7px; font-size: 13px; color: var(--dim); }
  .quote  { margin: 0; white-space: pre-wrap; font-size: 16.5px; line-height: 1.52;
            letter-spacing: -.004em; }
  .credit { margin: 8px 0 0; font-size: 12px; color: var(--dim);
            font-variant-numeric: tabular-nums; }

  .notes { margin: 11px 0 0; padding: 0; list-style: none;
           display: flex; flex-direction: column; gap: 3px; }
  .notes li { font-size: 12px; color: var(--warn); padding-left: 15px; position: relative; }
  .notes li::before { content: "!"; position: absolute; left: 3px; font-weight: 700; }

  /* ── the two selects ────────────────────────────────────────────────── */
  .shots { display: flex; gap: 8px; }
  .shots figure { margin: 0; width: 150px; }
  /* contain, not cover.
     The images are ALREADY cropped to exactly 5:7 by hermes_images/crop.py,
     which places the subject deliberately using edge energy and headroom.
     `object-fit: cover` re-crops on top of that — a second, blind, centred
     crop that shaves whatever the first one carefully kept, which is why
     subjects looked off-centre in the deck but correct on disk.
     `contain` shows the cropper's output exactly as saved. */
  .shots img { width: 150px; max-width: 100%; aspect-ratio: 5/7; object-fit: contain;
               border-radius: 8px; background: var(--sunken); display: block;
               border: 1px solid var(--line); cursor: zoom-in; }
  .shots figcaption { font-size: 11px; color: var(--dim); margin-top: 4px;
                      text-align: center; overflow: hidden; text-overflow: ellipsis;
                      white-space: nowrap; }
  .shots .none { width: 150px; aspect-ratio: 5/7; border-radius: 8px; display: grid;
                 place-items: center; font-size: 11px; text-align: center;
                 border: 1px dashed var(--line); color: var(--dim); }

  /* ── actions ────────────────────────────────────────────────────────── */
  .row { display: flex; gap: 8px; align-items: center; margin-top: 13px; flex-wrap: wrap; }
  button.act { font: inherit; font-size: 13px; padding: 6px 13px; border-radius: 8px;
               cursor: pointer; border: 1px solid var(--line);
               background: transparent; color: var(--fg); }
  button.act:hover { border-color: var(--dim); }
  /* One primary action per card. Copy is what George does seventy times a
     morning; the other two are secondary and look it. */
  button.go { border-color: transparent; font-weight: 600;
              background: var(--accent);
              color: color-mix(in srgb, var(--accent) 18%, #06080b); }
  button.go:hover { border-color: transparent;
                    background: color-mix(in srgb, var(--accent) 86%, #fff); }
  button.no:hover { border-color: var(--stop); color: var(--stop); }
  button.act[disabled] { cursor: default; opacity: .45; }
  .said { font-size: 12px; color: var(--ok); }
  .said.bad { color: var(--stop); }
  a.vod { font-size: 12px; color: var(--accent); margin-left: 2px; }

  .empty { padding: 40px 4px; color: var(--dim); font-size: 13.5px; }

  /* ── zoom ───────────────────────────────────────────────────────────── */
  /* The frame rules are closed mouth, sharp, right person. At 108px none of
     those can be checked, which is why the thumbnail is now 150px and clicking
     one opens it at full size. */
  .zoom { position: fixed; inset: 0; z-index: 20; display: grid; place-items: center;
          gap: 10px; background: rgba(6, 8, 11, .88); cursor: zoom-out; padding: 20px; }
  .zoom img { max-width: min(92vw, 520px); max-height: 82vh; width: auto;
              border-radius: 10px; border: 1px solid var(--line); }
  .zoom p { margin: 0; color: #e7e9ee; font-size: 13px; text-align: center; }

  /* ── the no-script fallback ─────────────────────────────────────────── */
  /* Same look as the built cards so a sandboxed frame shows a readable deck
     rather than an empty box.
     Every selector here is pinned to [data-review-card], which only the
     static markup carries. Written as `#deck > .card` it also matched the
     cards render() builds — and `display: block` then beat `.card`'s own
     `display: grid`, which dropped both photographs underneath the text on
     every card in the deck. */
  #deck > .card[data-review-card] { display: block; }
  #deck > .card[data-review-card] .meta { font-size: 12px; color: var(--dim); margin-bottom: 9px; }
  #deck > .card[data-review-card] .shots { display: flex; gap: 7px; margin-bottom: 10px; }
  #deck > .card[data-review-card] .shots img { border-radius: 6px; display: block; }
  #deck > .card[data-review-card] .shots-note { font-size: 11.5px; margin-bottom: 9px; color: var(--dim); }
  #deck > .card[data-review-card] .text { white-space: pre-wrap; line-height: 1.55; }
  #deck > .card[data-review-card] .note { font-size: 12px; color: var(--warn); margin-top: 7px; }

  .fallback { width: 100%; margin-top: 7px; font: 11.5px ui-monospace, monospace;
              padding: 7px 9px; border-radius: 7px; resize: vertical;
              border: 1px solid var(--line);
              background: var(--sunken); color: var(--fg); }

  @media (max-width: 680px) {
    .card { grid-template-columns: minmax(0, 1fr); }
    .shots figure, .shots img, .shots .none { width: 132px; }
    .keys { display: none; }
  }
</style>

<div class="bar">
  <div class="bar-top">
    <h1>Quote deck</h1>
    <div class="stats" id="tally"></div>
    <div class="keys"><kbd>j</kbd><kbd>k</kbd> move · <kbd>c</kbd> copy · <kbd>x</kbd> reject</div>
  </div>
  <div class="progress"><i id="progress"></i></div>
  <div class="filters">
    <button class="filter" id="f-all"  aria-pressed="true">all</button>
    <button class="filter" id="f-todo" aria-pressed="false">undecided</button>
    <button class="filter" id="f-ev"   aria-pressed="false">evergreen</button>
    <button class="filter" id="f-warn" aria-pressed="false">has warnings</button>
    <button class="filter" id="f-post" aria-pressed="false">postable</button>
    <button class="filter" id="f-over" aria-pressed="false">over 280</button>
  </div>
</div>
<div id="deck"></div>

<script>
const CARDS = __CARDS__;
const state = {};                       // id -> 'approved' | 'rejected'
let filter = 'all';
let cursor = 0;                         // index into the VISIBLE cards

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

  const ok = (msg) => { said.textContent = msg; said.className = 'said'; };

  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(card.text).then(() => {
      ok('✓ text copied · images saving — paste into X and drag them in');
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
  box.className = 'fallback'; box.rows = 6; box.value = card.text;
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
  const prompt = verdict === 'approved'
    ? `Approve card ${card.n} (id ${card.id}) from the review deck and compose it as an X draft. Do not post it.`
    : `Reject card ${card.n} (id ${card.id}) from the review deck. Record why it failed so the selection prompt learns from it.`;

  const result = bridge(prompt);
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

/* Six numbers on one line read as a sentence nobody parses. They are separate
   figures about separate things, so they get separate slots and the two that
   decide whether the morning is a good one — postable, and how much is left —
   are the ones coloured. */
function paintTally() {
  const yes  = Object.values(state).filter(v => v === 'approved').length;
  const no   = Object.values(state).filter(v => v === 'rejected').length;
  const over = CARDS.filter(c => c.over > 0).length;
  const left = CARDS.length - yes - no;
  const cells = [
    ['', CARDS.length, 'cards'],
    ['is-ok', CARDS.length - over, 'postable'],
    over ? ['is-over', over, 'over 280'] : null,
    ['', yes, 'approved'],
    ['', no, 'rejected'],
    ['', left, 'left'],
  ].filter(Boolean);
  document.getElementById('tally').innerHTML = cells.map(
    ([cls, n, label]) => `<span class="stat ${cls}"><b>${n}</b>${esc(label)}</span>`).join('');
  const done = CARDS.length ? (yes + no) / CARDS.length * 100 : 0;
  document.getElementById('progress').style.width = done + '%';
}

function visible(card) {
  if (filter === 'todo') return !state[card.id];
  if (filter === 'ev')   return card.shelf === 'evergreen';
  if (filter === 'warn') return card.notes.length > 0;
  if (filter === 'post') return !card.over;
  if (filter === 'over') return card.over > 0;
  return true;
}

/* Split for emphasis only. Every character of card.text is rendered, in order:
   the lead-in line, the words, the credit line. The copy button still sends
   card.text verbatim, so what is read is what is posted. */
function draftHtml(text) {
  const lines = String(text == null ? '' : text).split('\n');
  let lead = '';
  if (lines.length > 1 && /^\s*🎙️/.test(lines[0])) lead = lines.shift();
  let credit = '';
  for (let i = lines.length - 1; i >= 0; i--) {
    if (!lines[i].trim()) continue;
    if (/^\[[^\]]*\]$/.test(lines[i].trim())) credit = lines.splice(i, 1)[0];
    break;
  }
  return (lead ? `<p class="lead">${esc(lead)}</p>` : '')
       + `<p class="quote">${esc(lines.join('\n').replace(/^\n+|\n+$/g, ''))}</p>`
       + (credit ? `<p class="credit">${esc(credit)}</p>` : '');
}

function openZoom(src, caption) {
  const box = document.createElement('div');
  box.className = 'zoom';
  box.innerHTML = `<img src="${src}" alt="${esc(caption)}"><p>${esc(caption || 'no subject recorded')}</p>`;
  box.onclick = () => box.remove();
  document.addEventListener('keydown', function esc2(e) {
    if (e.key === 'Escape') { box.remove(); document.removeEventListener('keydown', esc2); }
  });
  document.body.appendChild(box);
}

function render() {
  const deck = document.getElementById('deck');
  deck.textContent = '';
  const shown = CARDS.filter(visible);

  if (!shown.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = 'No cards match this filter.';
    deck.appendChild(empty);
    paintTally();
    return;
  }

  shown.forEach(card => {
    const el = document.createElement('article');
    el.className = 'card';
    el.tabIndex = -1;
    if (card.voiceHold) el.classList.add('voice-hold');
    if (card.nameUnverified) el.classList.add('name-check');
    if (card.over > 0) el.classList.add('over');
    if (state[card.id]) el.dataset.state = state[card.id];

    const shots = [0, 1].map(i => card.thumbs[i]
      ? `<figure><img src="${card.thumbs[i]}" alt="${esc(card.subjects[i] || '')}" data-i="${i}">`
        + `<figcaption>${esc(card.subjects[i] || 'subject not recorded')}</figcaption></figure>`
      : `<div class="none">no<br>image</div>`).join('');

    const t = card.at;
    const stamp = `${Math.floor(t/3600)}h${String(Math.floor(t%3600/60)).padStart(2,'0')}m`;
    const link = card.vod + (card.vod.includes('youtube') ? '&t=' : '?t=') + t + 's';
    const pct = Math.min(100, Math.round(card.chars / 280 * 100));

    el.innerHTML = `
      <div>
        <div class="head">
          <span class="num">${String(card.n).padStart(2, '0')}</span>
          <span class="who">${esc(card.speaker || '—')}</span>
          <span class="chip${card.shelf === 'evergreen' ? ' ev' : ''}">${esc(card.shelf || '—')}</span>
          ${card.about ? `<span class="chip">about ${esc(card.about)}</span>` : ''}
          ${card.voiceHold ? `<span class="chip stop">VOICE HOLD</span>` : ''}
          ${card.nameUnverified ? `<span class="chip check">NAME CHECK</span>` : ''}
          <span class="budget${card.over ? ' is-over' : ''}">
            <span class="meter"><i style="width:${pct}%"></i></span>
            ${card.chars}/280${card.over ? ` · over by ${card.over}` : ''}
          </span>
        </div>
        <div class="draft">${draftHtml(card.text)}</div>
        ${card.notes.length ? `<ul class="notes">${card.notes.map(n => `<li>${esc(n)}</li>`).join('')}</ul>` : ''}
        <div class="row">
          <button class="act go" ${card.voiceHold ? 'disabled' : ''}>Copy text + save images</button>
          <button class="act img">Save images only</button>
          <button class="act no">Reject</button>
          <a class="vod" href="${esc(link)}" target="_blank" rel="noopener">VOD @ ${stamp}</a>
          <span class="said"></span>
        </div>
      </div>
      <div class="shots">${shots}</div>`;

    el.querySelector('.go').onclick = () => composeOnX(card, el);
    el.querySelector('.img').onclick = () => saveImages(card, el);
    el.querySelector('.no').onclick = () => decide(card, 'rejected', el);
    el.querySelectorAll('.shots img').forEach(img => {
      img.onclick = () => openZoom(img.src, card.subjects[Number(img.dataset.i)] || '');
    });
    deck.appendChild(el);
  });

  cursor = Math.min(cursor, shown.length - 1);
  paintTally();
}

/* Seventy cards is a lot of scrolling and aiming. j/k walk the deck, c copies
   the card under the cursor and x rejects it, so a morning can be done from
   the keyboard. Typing into the manual-copy textarea must not trigger any of
   this, hence the tag guard. */
function cards() { return Array.from(document.querySelectorAll('#deck > .card')); }

function moveTo(i) {
  const all = cards();
  if (!all.length) return;
  cursor = Math.max(0, Math.min(i, all.length - 1));
  all.forEach(c => c.classList.remove('cursor'));
  const el = all[cursor];
  el.classList.add('cursor');
  el.scrollIntoView({ block: 'nearest',
                      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches
                        ? 'auto' : 'smooth' });
}

document.addEventListener('keydown', e => {
  const tag = (e.target.tagName || '').toLowerCase();
  if (tag === 'textarea' || tag === 'input' || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === 'j') { moveTo(cursor + 1); e.preventDefault(); }
  else if (e.key === 'k') { moveTo(cursor - 1); e.preventDefault(); }
  else if (e.key === 'c' || e.key === 'x') {
    const el = cards()[cursor];
    if (!el) return;
    const btn = el.querySelector(e.key === 'c' ? '.go' : '.no');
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
