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
from re import error
import sys
import tempfile
from functools import lru_cache
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from deskfit import fit_for_card  # noqa: E402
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

# George: "It's fine if they're over 280 characters, that's not a problem.
# It's more so like the actual quotes themselves are correct." On his deck of
# 8 November this was 29 of 198 notes — a seventh of everything the deck had
# to say, about the one thing he had just said he does not care about.
_NOT_A_PROBLEM = re.compile(r"character\(s\) OVER the \d+ limit", re.I)

# Not about whether the card is right. The news matcher fires on the quote's
# words, and on that same deck five of the seven LOUD flags were "🔥 NEWS —
# nobody: the desk is covering this now (matched 'nobody')". Keeping them,
# because a desk that drops its own notes is the defect this codebase keeps
# relearning — but not at the top of the card in red.
_ASIDE = re.compile(r"^\s*(🔥\s*NEWS|NEWS)\b", re.I)


# A note's SHORT LABEL. George, reading the deck: "'NAME THE SUBJECT — lead-in
# says a player/a team and names nobody; the name is usually in the question
# being answered (this also costs the card its second photo)' — stuff like this
# is pointless". The note is not pointless; its length is. On his 9 November
# deck the same seventeen cards carried that same sixty-word paragraph, and
# three more families repeated across another ninety. So each recurring note
# gets three words and keeps its full text one click away.
_LABELS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bACCUSATION\b", re.I),                       "accusation — verify"),
    (re.compile(r"\bslur\b", re.I),                             "slur in the quote"),
    (re.compile(r"co-stream|nothing in the audio proves|voice unverified"
                r"|UNVERIFIED SPEAKER", re.I),                   "voice unverified"),
    (re.compile(r"guest appearance", re.I),                      "guest on another stream"),
    (re.compile(r"STITCHED FROM (\d+) TAKES", re.I),             "stitched from {0} takes"),
    (re.compile(r"asks a question and then answers it", re.I),   "Q&A — check who asked"),
    (re.compile(r"crosses a speaker turn", re.I),                "crosses a speaker turn"),
    (re.compile(r"'([^']+)' is not in roster\.json", re.I),      "unknown name: {0}"),
    (re.compile(r"the speaker said '([^']+)' and the model read", re.I),
                                                                 "misread name: {0}"),
    (re.compile(r"does not resolve to anyone on the roster", re.I), "name off the roster"),
    # These three look like one family and are not. The first is a generic
    # nudge George called pointless; the other two name the exact thing the
    # reader will not understand, and that is the most common real problem in
    # a deck — 92 of 140 cards on 9 November. So the specific ones keep their
    # specifics and the generic one does not get to drown them.
    (re.compile(r"NEEDS SETUP TO POST:\s*(.{3,58})", re.I),       "needs setup: {0}"),
    (re.compile(r"SUBJECT ONLY IN THE LEAD-IN:\s*'?([^']{1,18})'?", re.I),
                                                                 "'{0}' never named"),
    (re.compile(r"NAME THE SUBJECT", re.I),                      "subject unnamed"),
    (re.compile(r"no checkable claim and no stated view", re.I), "no claim, no view"),
    (re.compile(r"no capitals of its own", re.I),                "no capitals in transcript"),
    (re.compile(r"CONTEXT RESTORED: \+(\d+) word", re.I),        "context restored (+{0} words)"),
    (re.compile(r"(\d+) is a GROUP shot", re.I),                 "group photo"),
    (re.compile(r"second image is ([^,]+),", re.I),              "2nd photo: {0}"),
    (re.compile(r"no photo of ([^\s]+) found", re.I),            "no photo: {0}"),
    (re.compile(r"no usable photo of (.+?) as a squad", re.I),   "no team photo: {0}"),
    (re.compile(r"(\d+) unused speaker shoot", re.I),            "photos about to repeat"),
    (re.compile(r"(\d+) photo\(s\) refused for being somebody else", re.I),
                                                                 "{0} photos refused"),
    (re.compile(r"(\d+) photo\(s\) of (?:\S+) from the desk's own verified set", re.I),
                                                                 "{0} verified photos used"),
    (re.compile(r"listen before posting", re.I),                "clip: listen first"),
    (re.compile(r"casters not checked", re.I),                  "casters not checked"),
    (re.compile(r"from a (\w+) clip — the stream date is unknown", re.I),
                                                                 "clip: date is the upload"),
    (re.compile(r"character\(s\) OVER", re.I),                   "over 280"),
]

# Which band a note belongs in, which is the only thing that should decide
# whether a card reads as ready. Three questions, in the desk's own risk order:
#   stop    could put words in the wrong mouth, or is legally exposed
#   decide  the editor has to make a call before it posts
#   info    a fact about the card. Not a decision, and it was making 133 of 140
#           cards look unresolved when only 80 of them were.
_STOP = re.compile(r"\bACCUSATION\b|\bslur\b|co-stream|voice unverified"
                   r"|UNVERIFIED SPEAKER|nothing in the audio proves"
                   r"|guest appearance", re.I)
_DECIDE = re.compile(r"STITCHED FROM|asks a question and then answers"
                     r"|crosses a speaker turn|is not in roster\.json"
                     r"|and the model read it as|does not resolve to anyone"
                     r"|SUBJECT ONLY IN THE LEAD-IN"
                     r"|NEEDS SETUP TO POST|no capitals of its own"
                     r"|listen before posting|casters not checked", re.I)


def note_label(text: str) -> str:
    """Three words for a note the deck shows a hundred times, or ''."""
    for pattern, template in _LABELS:
        match = pattern.search(text or "")
        if not match:
            continue
        if "{0}" in template:
            try:
                return template.format(match.group(1))
            except (IndexError, error):
                return template.replace(" ({0} words)", "").replace("{0}", "").strip()
        return template
    return ""


def note_band(text: str, kind: str, held: bool = False) -> str:
    """How loud this note should be. `held` is the card's own voiceUnverified.

    The band used to be read entirely out of the note's PROSE. That works until
    two code paths write the same kind of warning in different words, which is
    what happened on the 9 November deck: five bylines were stripped by
    attribution.py, whose wording contains "voice unverified" and bands stop,
    while the sixth was stripped by collect_batches.mark_cross_stream_shared_
    audio, whose wording ("also in yayster's VOD") matches neither list. That
    card banded info. It was excluded from the held filter, left out of the
    held count, and shown without a flag line — and it was the ONE hold of the
    six that was correct, a shared party where two streamers' audio carries the
    same words.

    So the flag now decides, and the prose only refines. A card the desk could
    not attribute is a stop whatever words the warning happens to use.
    """
    text = text or ""
    if held and kind == "flag":
        return "stop"
    if _NOT_A_PROBLEM.search(text):
        return "info"
    if _ASIDE.match(text) or _ALREADY_FIXED.match(text):
        return "info"
    if _STOP.search(text):
        return "stop"
    if _DECIDE.search(text):
        return "decide"
    return "info"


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
    full text is one click away. `short` is a three-word version for the
    families that repeat across a whole deck, and `band` is the only field
    that should decide whether a card counts as ready to post.
    """
    out: list[dict] = []
    # Whatever wrote the warning, a card whose speaker could not be confirmed
    # bands stop. See note_band: the sixth hold on the 9 November deck came
    # from a different code path with different wording and banded info.
    held = bool(card.get("voiceUnverified"))
    for kind, notes in (("check", card.get("verify")),
                        ("photo", card.get("imageWarnings")),
                        ("flag", card.get("_warnings"))):
        for note in notes or []:
            text = str(note).strip()
            if not text:
                continue
            if _NOT_A_PROBLEM.search(text):
                continue
            if _ASIDE.match(text):
                settled = "aside"
            elif kind == "flag" and _ALREADY_FIXED.match(text):
                settled = "fixed"
            else:
                settled = kind
            head, _, rest = text.partition(" — ")
            out.append({"kind": settled, "label": head.strip(),
                        "rest": rest.strip(), "full": text,
                        "short": note_label(text) or head.strip()[:40],
                        "band": note_band(text, settled, held)})
    return out


# Twitch deletes a partner's past broadcasts after 60 days. vod_dates.json
# holds the publish time for the VODs the desk has seen, so the deck can say
# which of its links are already dead instead of offering all of them alike.
_VOD_DATES = Path(__file__).with_name("vod_dates.json")


@lru_cache(maxsize=1)
def _vod_published() -> dict[str, int]:
    try:
        raw = json.loads(_VOD_DATES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, int] = {}
    for url, entry in raw.items():
        stamp = (entry or {}).get("timestamp") if isinstance(entry, dict) else entry
        if isinstance(stamp, (int, float)):
            out[str(url)] = int(stamp)
    return out


# Twitch links are checked by age: a partner's VOD is gone after 60 days.
# YouTube links were checked by nothing at all, so a card whose offset is past
# the end of its own source looked exactly like one that lands. The duration is
# already on disk — youtube_inbox.py writes "seconds" into the metadata JSON
# beside the audio it uploads, and the cloud job mounts that bucket at
# VQD_YOUTUBE_INBOX — so this is reading a number the desk already has rather
# than fetching anything.
_YT_ID = re.compile(r"(?:v=|youtu\.be/|/shorts/)([A-Za-z0-9_-]{6,})")


def youtube_id(url: str) -> str:
    m = _YT_ID.search(url or "")
    return m.group(1) if m else ""


@lru_cache(maxsize=1)
def _youtube_durations() -> dict[str, int]:
    """Video id -> length in seconds, from the inbox the Mac fills.

    Empty when the inbox is not mounted, which is the honest answer: a missing
    inbox means the deck does not know the length, and not knowing must read
    the same as the Twitch case — keep the link, say nothing.
    """
    inbox = os.environ.get("VQD_YOUTUBE_INBOX")
    if not inbox:
        return {}
    out: dict[str, int] = {}
    try:
        for meta in Path(inbox).glob("*/*.json"):
            try:
                row = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            vid, secs = row.get("id"), row.get("seconds")
            if vid and isinstance(secs, (int, float)) and secs > 0:
                out[str(vid)] = int(secs)
    except OSError:
        return {}
    return out


@lru_cache(maxsize=1)
def _inbox_uploads() -> dict[str, str]:
    """Video id and page URL -> upload date (YYYY-MM-DD), from the same inbox.

    youtube_inbox.py records yt-dlp's upload_date beside every clip it saves.
    Read here as well as stamped by clip_channels, so a card cut before the
    stamp existed still gets its date. Empty when the inbox is not mounted.
    """
    inbox = os.environ.get("VQD_YOUTUBE_INBOX")
    if not inbox:
        return {}
    out: dict[str, str] = {}
    try:
        for meta in Path(inbox).glob("*/*.json"):
            try:
                row = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(row, dict):
                continue
            day = _iso_day(row.get("uploadDate"))
            if not day:
                continue
            if row.get("id"):
                out[str(row["id"])] = day
            if row.get("url"):
                out[str(row["url"])] = day
    except OSError:
        return {}
    return out


def _iso_day(raw) -> str:
    """'20261113' or '2026-11-13' -> '2026-11-13'; anything else -> ''."""
    text = str(raw or "").strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def upload_date(card: dict) -> str:
    """When the card's source video went up (YYYY-MM-DD), or '' if unknown.

    The Quote Desk keeps a YouTube card for three days counted from this date
    (board/refresh.py). A YouTube card has no closing "[Source, Mon DD]" line
    to read a date from, so before this field existed every one was dropped
    the morning after it appeared. Unknown stays unknown: the desk drops an
    undated card rather than dating it by when it was first seen.
    """
    stamped = _iso_day(card.get("clipUploaded"))
    if stamped:
        return stamped
    known = _inbox_uploads()
    if not known:
        return ""
    for key in (youtube_id(card.get("vodUrl") or ""), card.get("vodUrl") or "",
                card.get("clipUrl") or ""):
        if key and key in known:
            return known[key]
    return ""


def youtube_overrun(card: dict) -> tuple[int, int] | None:
    """(offset, duration) when a YouTube link cannot land, else None.

    None covers both "not YouTube" and "length unknown". Only a measured
    overrun is reported, because claiming a good link is broken costs the
    editor the card.
    """
    url = card.get("vodUrl") or ""
    if "youtube" not in url and "youtu.be" not in url:
        return None
    dur = _youtube_durations().get(youtube_id(url))
    if not dur:
        return None
    at = int(card.get("startSeconds") or 0)
    return (at, dur) if at >= dur else None


def vod_age_days(card: dict, now: float | None = None) -> float | None:
    """How old the source VOD is, or None when the desk does not know.

    None means "say nothing" — the deck keeps the link rather than hiding a
    source it cannot date. Guessing an age would hide working VODs, which is
    a worse failure than showing one that turns out to be gone.
    """
    stamp = _vod_published().get(card.get("vodUrl") or "")
    if stamp:
        import time
        return ((now if now is not None else time.time()) - stamp) / 86400.0
    # vod_dates.json only holds what the desk happened to record, and it held
    # none of the four VODs in the 6 September batch. The credit line carries
    # the date the words were said — "[FNS Stream, Sep 6]" — and for a live
    # broadcast that is the VOD's date, so it is the right second source.
    if card.get("sourceKind") == "clip":
        return None        # a clip's credit is its upload date, not the stream's
    from datetime import date as _date
    when = _date.fromtimestamp(now) if now is not None else None
    age = card_age_days(card, today=when)
    return float(age) if age is not None else None


def card_payload(cards: list[dict], thumb_width: int = THUMB_WIDTH,
                 with_downloads: bool = False) -> list[dict]:
    """The deck's cards as data. Exactly what build() renders, nothing else.

    This list has always existed — build() constructs it and json.dumps's it
    straight into the page — and has always been thrown away. The consequence
    is visible in live_watch.rendered_deck_counts, which regex-scrapes
    data-review-card="1" back out of the finished HTML because the pipeline has
    no data file of its own to count.

    It must be taken HERE and not from <tag>-full.json: the renderer applies
    --only-complete, --max-age-days and the held-cards reorder that the
    enriched batch knows nothing about, so the batch is an upper bound rather
    than a record of what shipped. That gap already opened a blank deck once,
    on 3 September, when a count of 2 came from a file the renderer had dropped
    both cards from.
    """
    return _payload(cards, thumb_width, with_downloads)


def build(cards: list[dict], thumb_width: int = THUMB_WIDTH,
          with_downloads: bool = False) -> str:
    payload = _payload(cards, thumb_width, with_downloads)
    return _render(payload)


def _payload(cards: list[dict], thumb_width: int = THUMB_WIDTH,
             with_downloads: bool = False) -> list[dict]:
    payload = []
    for index, card in enumerate(cards, 1):
        images = card.get("images", [])
        text = card.get("tweetDraft", "")
        try:
            # A card cut before a flag decision keeps its old flag; the deck shows the decided one.
            from editorial import correct_decided_team_flags
            text = correct_decided_team_flags(text)
        except Exception:  # noqa: BLE001 - a deck without the correction beats no deck
            pass
        fit_points, fit_why = fit_for_card(card)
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
            # THE NAME, always, and never a sentence about the name.
            #
            # This used to append " stream" when the voice was unverified, so
            # the field read "sideshow stream" — a hedge meaning "this came off
            # his stream, we are not claiming he said it". The intention was
            # right and the mechanism was wrong: it put the hedge inside the
            # identity, so the same person arrived under two names. Grouping,
            # sorting, searching and counting all split him in two, and a deck
            # of 140 cards reported 17 streamers where there were 11.
            #
            # The hedge is not lost, because it was never the only one. A held
            # card already carries `voiceHold`, which draws a VOICE HOLD tag
            # beside this very name in both the fallback markup and the live
            # card, adds the .voice-hold class, and disables its Copy button.
            # Three signals that cannot be mistaken for part of a handle.
            "speaker": card.get("_streamer", ""),
            "shelf": card.get("shelfLife", ""),
            "about": card.get("aboutTeam", ""),
            "vod": card.get("vodUrl", ""),
            "at": int(card.get("startSeconds") or 0),
            # Length of the YouTube source when the desk knows it, so the deck
            # can tell a link that lands from one that points past the end of
            # its own video. 0 means "not known", never "zero seconds".
            "vodSeconds": (_youtube_durations().get(
                youtube_id(card.get("vodUrl") or "")) or 0),
            "voiceHold": bool(card.get("voiceUnverified")),
            # standalone.judge_and_order's verdict. The Quote Desk takes the deck
            # in turns by streamer (8 Dec 2026) and needs it to keep a "voice
            # doubt" below every postable card, as the deck itself ships them.
            "standalone": str(card.get("_standalone") or ""),
            "nameUnverified": bool(card.get("nameUnverified")),
            # _warnings carries the attribution verdict. It was being set on
            # the card and never rendered, so ten sliggy cards that the desk
            # had ALREADY flagged as possibly-not-the-streamer looked clean in
            # the deck and went out under his byline. A warning nobody sees is
            # not a warning.
            "notes": classify_notes(card),
            "score": float(card.get("_score") or 0.0),
            # Two different questions, and the deck shows both. `score` is the
            # desk's own soundness rank; `fit` is how much the card resembles
            # the 204 posts on the account, with the reasons that made it.
            "vodAgeDays": vod_age_days(card),
            # When the source video was uploaded, for clips: the Quote Desk's
            # three-day YouTube window counts from it. '' when unknown.
            "uploaded": upload_date(card),
            "fit": fit_points,
            "fitWhy": fit_why,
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
    return payload


def _render(payload: list[dict]) -> str:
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
  /* Layout: a board. Cards tile across the window so a morning is read in
     glances rather than sixty scrolls, and the column width, text size and
     photograph size are the reader's to set — a card is judged differently
     when the question is "is this worth posting" than when it is "is that
     the right face".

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
    /* set by the display controls */
    --col:    320px;
    --deck:   min(100%, 2200px);
    --draft:  14.5px;
    --pad:    13px;
    --gap:    14px;
    --shot:   1;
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
         font: 14px/1.45 var(--font, ui-sans-serif, system-ui, sans-serif); }
  /* #deck is styled here rather than being given a class, because build()
     finds the empty deck container by its exact opening tag to inject the
     no-script cards. A class on that tag silently skipped the injection and
     the deck simply had no fallback. This comment deliberately does not
     spell the tag out: when it did, the replace matched the comment too and
     every card was injected twice. */
  .wrap { max-width: var(--deck); margin-inline: auto; padding-inline: 18px; }
  #deck { max-width: var(--deck); margin-inline: auto; padding: 4px 18px 60px;
          display: grid; gap: var(--gap); align-items: start;
          grid-template-columns: repeat(auto-fill, minmax(var(--col), 1fr)); }

  /* ── header ─────────────────────────────────────────────────────────── */
  .bar { position: sticky; top: 0; z-index: 5; background: var(--ink);
         border-bottom: 1px solid var(--line); }
  .bar .wrap { padding-block: 10px 9px; }
  .bar-top { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; }
  .mark { font-size: 11px; font-weight: 700; letter-spacing: .14em;
          text-transform: uppercase; color: var(--dim); }
  .tally { font-size: 12.5px; color: var(--dim); font-variant-numeric: tabular-nums; }
  .tally b { color: var(--paper); font-weight: 650; }
  .tally .bad { color: var(--red); }
  .keys { margin-left: auto; font-size: 11px; color: var(--dim); }
  .keys kbd { font: inherit; font-weight: 700; color: var(--paper); background: var(--sunken);
              border: 1px solid var(--line); border-bottom-width: 2px; border-radius: 4px;
              padding: 0 4px; margin: 0 1px 0 6px; }

  .filters { display: flex; gap: 13px; flex-wrap: wrap; margin-top: 8px; }
  .filter { font: inherit; font-size: 12px; padding: 0 0 3px; cursor: pointer;
            border: 0; border-bottom: 2px solid transparent; background: none;
            color: var(--dim); }
  .filter:hover { color: var(--paper); }
  .filter[aria-pressed="true"] { color: var(--paper); border-bottom-color: var(--red); }

  .tools { display: flex; gap: 8px; align-items: center; flex-wrap: wrap;
           margin-top: 9px; font-size: 12px; color: var(--dim); }
  .tools select, .tools input[type="search"] {
    font: inherit; font-size: 12px; color: var(--paper); background: var(--sunken);
    border: 1px solid var(--line); border-radius: 5px; padding: 3px 7px; }
  .tools label { display: flex; gap: 5px; align-items: center; }
  .tools input[type="search"] { flex: 1 1 140px; min-width: 100px; }
  .tools input[type="checkbox"] { accent-color: var(--red); }

  .group { grid-column: 1 / -1; font-size: 11px; letter-spacing: .12em;
           text-transform: uppercase; color: var(--dim); font-weight: 700;
           margin: 14px 0 0; padding-bottom: 6px; border-bottom: 1px solid var(--line); }

  /* ── one card ───────────────────────────────────────────────────────── */
  .card { background: var(--raised); border: 1px solid var(--line);
          border-left: 3px solid transparent; border-radius: 9px;
          padding: var(--pad) calc(var(--pad) + 1px);
          display: flex; flex-direction: column; min-width: 0; }
  .card:focus-visible, .card.cursor { outline: 2px solid var(--paper); outline-offset: 3px; }
  .card[data-state="approved"] { opacity: .38; }
  .card[data-state="rejected"] { opacity: .26; }
  .card.name-check{ border-left-color: var(--gold); }
  .card.voice-hold{ border-left-color: var(--red);
                    background: color-mix(in srgb, var(--red) 9%, var(--raised)); }

  .meta { display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap;
          font-size: 11px; color: var(--dim); margin-bottom: 9px; }
  .meta .n { font-variant-numeric: tabular-nums; font-weight: 700; }
  .meta .who { color: var(--paper); font-weight: 650; font-size: 12px; }
  .meta .sep { opacity: .4; }
  .meta .sep:has(+ .fit) { margin-left: auto; }
  /* How much this looks like what the account posts, 0-100, measured against
     204 audited posts. Hover for the reasons: a number George cannot
     interrogate is a number he will not trust. */
  .fit { margin-right: 2px; font-variant-numeric: tabular-nums; font-weight: 700;
         cursor: help; }
  .fit.hot  { color: var(--green); }
  .fit.warm { color: var(--dim); }
  .fit.cold { color: var(--dim); opacity: .5; }
  .meta .len { font-variant-numeric: tabular-nums; margin-left: 6px; }
  .meta .len.bad { color: var(--red); font-weight: 650; }
  .meta .stop  { color: var(--red);  font-weight: 700; }
  .meta .check { color: var(--gold); font-weight: 700; }
  .meta .edited { color: var(--green); font-weight: 650; }

  /* The draft, exactly as it will be posted. */
  .draft { white-space: pre-wrap; font-size: var(--draft); line-height: 1.45;
           overflow-wrap: anywhere; }
  /* Where X's limit falls, and everything after it. Naming a number left
     George counting backwards from the end to find the place; this is the
     place. It is not a delete-this instruction — the run reaches the credit
     line, which has to stay — it is how much has to come out of the card. */
  textarea.edit { width: 100%; font: inherit; font-size: var(--draft); line-height: 1.45;
                  color: var(--paper); background: var(--sunken);
                  border: 1px solid var(--green); border-radius: 7px;
                  padding: 9px; resize: vertical; }

  /* ── the two selects ────────────────────────────────────────────────── */
  .shots { display: flex; gap: 7px; margin-top: 11px; }
  .shots figure { margin: 0; flex: 1 1 0; min-width: 0; }
  /* contain, not cover.
     The images are ALREADY cropped to exactly 5:7 by hermes_images/crop.py,
     which places the subject deliberately using edge energy and headroom.
     `object-fit: cover` re-crops on top of that — a second, blind, centred
     crop that shaves whatever the first one carefully kept, which is why
     subjects looked off-centre in the deck but correct on disk.
     `contain` shows the cropper's output exactly as saved. */
  .shots img { width: 100%; aspect-ratio: 5/7; object-fit: contain; display: block;
               border-radius: 6px; background: var(--sunken);
               border: 1px solid var(--line); cursor: zoom-in; }
  .shots figcaption { font-size: 10.5px; color: var(--dim); margin-top: 4px;
                      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .shots .none { flex: 1 1 0; aspect-ratio: 5/7; border-radius: 6px; display: grid;
                 place-items: center; font-size: 11px; border: 1px dashed var(--line);
                 color: var(--dim); }
  /* "Images: small" keeps both frames — the second photograph is part of the
     post — but at a size for spotting the wrong person, not for judging one.
     "off" is for reading quotes only; click a card's VOD or zoom to check. */
  :root[data-shot="small"] .shots figure { flex: 0 0 76px; }
  :root[data-shot="off"] .shots, :root[data-shot="off"] .photo-notes { display: none; }
  .photo-notes { margin: 6px 0 0; font-size: 10.5px; color: var(--dim); }
  :root[data-notes="off"] .photo-notes,
  :root[data-notes="off"] .checks,
  :root[data-notes="off"] .fixed { display: none; }

  /* ── notes, by what they actually are ───────────────────────────────── */
  .flagline { margin: 11px 0 0; padding-left: 9px; font-size: 12px;
              color: var(--red); border-left: 2px solid var(--red); }
  .checks { margin: 10px 0 0; padding: 0; list-style: none;
            display: flex; gap: 5px; flex-wrap: wrap; }
  .checks button { font: inherit; font-size: 10.5px; cursor: pointer;
                   border: 1px solid color-mix(in srgb, var(--gold) 45%, transparent);
                   color: var(--gold); background: none;
                   border-radius: 999px; padding: 1px 8px; text-align: left; }
  /* A misspelt name is the one defect that makes a card useless, so it is a
     line across the card and not a pill among pills. "Kiko" shipped for
     keiko and "Lucho" for lukxo while the desk had flagged both. */
  .checks li.word { flex-basis: 100%; }
  .checks li.word button { display: block; width: 100%; border-radius: 6px;
                           border-color: var(--gold); font-size: 12px;
                           padding: 5px 9px; font-weight: 600;
                           background: color-mix(in srgb, var(--gold) 12%, transparent); }
  .checks button:hover { border-color: var(--gold); }
  .checks .rest { display: block; width: 100%; font-size: 11px; color: var(--dim);
                  margin-top: 4px; }
  .checks .rest[hidden] { display: none; }
  .fixed { margin-top: 9px; font-size: 10.5px; color: var(--dim); }
  .fixed summary { cursor: pointer; }
  .fixed div { margin-top: 3px; padding-left: 10px; }

  /* ── actions ────────────────────────────────────────────────────────── */
  .row { display: flex; gap: 9px; align-items: center; margin-top: auto;
         padding-top: 13px; flex-wrap: wrap; }
  button.act { font: inherit; font-size: 12.5px; padding: 5px 0; cursor: pointer;
               border: 0; background: none; color: var(--dim); }
  button.act:hover { color: var(--paper); }
  /* Paper on ink. One primary action, the one done seventy times a morning. */
  button.go { background: var(--paper); color: var(--ink); font-weight: 650;
              padding: 6px 13px; border-radius: 5px; }
  button.go:hover { background: color-mix(in srgb, var(--paper) 88%, var(--red)); }
  button.no:hover { color: var(--red); }
  button.act[disabled] { cursor: default; opacity: .35; }
  button.act[disabled]:hover { color: var(--dim); }
  .said { font-size: 11.5px; color: var(--green); flex-basis: 100%; }
  .said:empty { display: none; }
  .said.bad { color: var(--red); }
  a.vod { font-size: 11.5px; color: var(--dim); margin-left: auto;
          font-variant-numeric: tabular-nums; }
  a.vod:hover { color: var(--paper); }
  .vod.gone { font-size: 11.5px; color: var(--dim); margin-left: auto; opacity: .65;
              cursor: help; text-decoration: line-through; }

  .empty { grid-column: 1 / -1; padding: 48px 0; color: var(--dim); }

  /* ── zoom ───────────────────────────────────────────────────────────── */
  .zoom { position: fixed; inset: 0; z-index: 20; display: grid; place-items: center;
          gap: 12px; align-content: center; cursor: zoom-out; padding: 24px;
          background: color-mix(in srgb, var(--ink) 92%, #000); }
  .zoom img { max-width: min(92vw, 560px); max-height: 80vh; width: auto;
              border-radius: 10px; border: 1px solid var(--line); }
  .zoom p { margin: 0; color: var(--paper); font-size: 13px; text-align: center; }

  /* ── the no-script fallback ─────────────────────────────────────────── */
  #deck > .card[data-review-card] { display: block; }
  #deck > .card[data-review-card] .meta { display: block; }
  #deck > .card[data-review-card] .shots-note { font-size: 11px; margin-bottom: 9px;
                                                color: var(--dim); }
  #deck > .card[data-review-card] .text { white-space: pre-wrap; }
  #deck > .card[data-review-card] .note { font-size: 12px; color: var(--gold); margin-top: 7px; }
  .voice-hold-tag { color: var(--red); font-weight: 700; }
  .name-check-tag { color: var(--gold); font-weight: 700; }

  .fallback { width: 100%; margin-top: 7px; font: 11.5px ui-monospace, monospace;
              padding: 7px 9px; border-radius: 6px; resize: vertical;
              border: 1px solid var(--line); background: var(--sunken); color: var(--paper); }

  @media (max-width: 560px) { .keys { display: none; } }
</style>

<div class="bar">
  <div class="wrap">
    <div class="bar-top">
      <span class="mark">Quote deck</span>
      <span class="tally" id="tally"></span>
      <span class="keys"><kbd>J</kbd><kbd>K</kbd> move <kbd>C</kbd> copy <kbd>E</kbd> edit <kbd>X</kbd> reject</span>
    </div>
    <div class="filters">
      <button class="filter" id="f-all"  aria-pressed="true">all</button>
      <button class="filter" id="f-todo" aria-pressed="false">undecided</button>
      <button class="filter" id="f-warn" aria-pressed="false">needs checking</button>
    </div>
    <div class="tools">
      <select id="sort" aria-label="Sort">
        <option value="deck">deck order</option>
        <option value="streamer">streamer</option>
        <option value="fit">best fit</option>
        <option value="score">desk score</option>
        <option value="flags">most to check</option>
      </select>
      <select id="cols" aria-label="Columns">
        <option value="auto">fit columns</option>
        <option value="1">1 column</option>
        <option value="2">2 columns</option>
        <option value="3">3 columns</option>
        <option value="4">4 columns</option>
        <option value="5">5 columns</option>
        <option value="6">6 columns</option>
      </select>
      <select id="size" aria-label="Text size">
        <option value="13">small text</option>
        <option value="14.5" selected>normal text</option>
        <option value="17">large text</option>
      </select>
      <select id="shot" aria-label="Photographs">
        <option value="big">photos big</option>
        <option value="small" selected>photos small</option>
        <option value="off">no photos</option>
      </select>
      <label><input type="checkbox" id="grouped" checked> group</label>
      <label><input type="checkbox" id="notes" checked> notes</label>
      <input type="search" id="find" placeholder="search">
    </div>
  </div>
</div>
<div id="deck"></div>

<script>
const CARDS = __CARDS__;
const state = {};                       // id -> 'approved' | 'rejected'
const edits = {};                       // id -> text George has cut by hand
let filter = 'all', sortBy = 'deck', grouped = true, query = '', showNotes = true;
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

/* The deck is rebuilt every morning, so the reader's layout has to outlive
   it. Storage is per-browser and can be absent or throw outright in a private
   window, so every touch is guarded and the page is correct without it. */
// Versioned. A saved preference beats a default, so changing a default is
// invisible to anyone who has used the deck before: "group by streamer" was
// switched on here and still came up off, because an older sitting had
// written grouped:false. Bump this whenever the defaults change.
const PREFS = 'vqd-deck-prefs-2';
function savePrefs() {
  try {
    localStorage.setItem(PREFS, JSON.stringify({
      sortBy, grouped, showNotes,
      cols: document.getElementById('cols').value,
      size: document.getElementById('size').value,
      shot: document.getElementById('shot').value,
    }));
  } catch (e) { /* no storage: the controls still work for this sitting */ }
}
function loadPrefs() {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem(PREFS) || 'null'); } catch (e) { saved = null; }
  if (!saved) return;
  const set = (id, value) => { if (value != null) document.getElementById(id).value = value; };
  set('cols', saved.cols); set('size', saved.size); set('shot', saved.shot);
  if (saved.sortBy) { sortBy = saved.sortBy; document.getElementById('sort').value = sortBy; }
  grouped = !!saved.grouped;   document.getElementById('grouped').checked = grouped;
  showNotes = saved.showNotes !== false;
  document.getElementById('notes').checked = showNotes;
}

function applyDisplay() {
  const root = document.documentElement;
  const cols = document.getElementById('cols').value;
  // "fit" lets the browser decide from the window; a fixed count divides it.
  root.style.setProperty('--col', cols === 'auto' ? '320px'
                                 : `calc((100% - ${(cols - 1) * 14}px) / ${cols})`);
  root.style.setProperty('--deck', cols === '1' ? '680px' : 'min(100%, 2200px)');
  const size = Number(document.getElementById('size').value);
  root.style.setProperty('--draft', size + 'px');
  // The draft is under half a card. Padding and the grid gap move with the
  // text, or "small text" only ever shaves 7% off the height.
  root.style.setProperty('--pad', (size <= 13 ? 9 : size >= 17 ? 16 : 13) + 'px');
  root.style.setProperty('--gap', (size <= 13 ? 9 : size >= 17 ? 16 : 14) + 'px');
  root.dataset.shot = document.getElementById('shot').value;
  root.dataset.notes = showNotes ? 'on' : 'off';
  savePrefs();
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
    said.textContent = 'Verify the speaker first';
    said.className = 'said bad';
    return;
  }

  // Whatever is on screen now, including anything cut by hand.
  const text = textOf(card);
  const ok = (msg) => { said.textContent = msg; said.className = 'said'; };

  // Copy does two jobs and used to claim both while doing one. saveImages was
  // called quiet, so a deck built without --with-images copied the text and
  // said "images saving" with no images to save and nothing to say otherwise.
  // Never report work that did not happen.
  const haveFiles = !!(card.files && card.files.length);

  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(() => {
      ok(haveFiles ? 'Copied, images saving'
                   : 'Text copied. No image files in this build — save them from the card');
      if (!haveFiles) said.className = 'said bad';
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
  said.textContent = 'Clipboard blocked — text selected below, press ⌘C';
  said.className = 'said bad';
}

function saveImages(card, host, quiet) {
  const said = host.querySelector('.said');
  if (!card.files || !card.files.length) {
    // Said whether or not the caller asked to be quiet: a button that does
    // nothing and reports nothing is the defect this deck was built to avoid.
    said.textContent = 'No image files in this deck — it was built without them';
    said.className = 'said bad';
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
    said.textContent = 'Saving ' + card.files.length + ' image(s)';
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
    said.textContent = verdict === 'approved' ? 'Sent' : 'Rejected';
    said.className = 'said';
  } else {
    // No bridge: never pretend it worked. Offer the text to run by hand.
    said.textContent = 'No chat bridge here — copy this to me:';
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
  const left = CARDS.length - yes - no;
  document.getElementById('tally').innerHTML =
    `<b>${left}</b> left of ${CARDS.length}`
    + (yes ? ` · <b>${yes}</b> copied` : '')
    + (no ? ` · <b>${no}</b> rejected` : '');
}

/* ── which cards, in what order ──────────────────────────────────────── */
function matchesQuery(card) {
  if (!query) return true;
  const hay = [textOf(card), card.speaker, card.about,
               ...card.notes.map(n => n.full)].join(' ').toLowerCase();
  return hay.includes(query);
}

function visible(card) {
  if (!matchesQuery(card)) return false;
  if (filter === 'todo') return !state[card.id];
  if (filter === 'warn') return card.notes.some(n => n.band === 'stop' || n.band === 'decide')
                              || card.voiceHold || card.nameUnverified;
  return true;
}

// What BLOCKS a card, not what it carries. Counting every note made 133 of
// 140 cards on the 9 November deck look unresolved when most of what they held
// was a fact about a photo. See note_band.
const toCheck = c => c.notes.filter(n => n.band === 'stop' || n.band === 'decide').length;
const SORTS = {
  streamer: (a, b) => a.speaker.localeCompare(b.speaker) || a.n - b.n,
  fit:      (a, b) => b.fit - a.fit || a.n - b.n,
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
  // No limit marking. The deck used to strike a red run through everything
  // past 280 characters, which reads as "this is wrong" over words that are
  // right — and George posts longer than 280 anyway. The count stays in the
  // meta line as information; it is not a verdict.
  return esc(textOf(card));
}

function metaHtml(card) {
  const edited = (card.id in edits) && edits[card.id] !== card.text;
  return [
    `<span class="n">${String(card.n).padStart(2, '0')}</span>`,
    `<span class="who">${esc(card.speaker || '—')}</span>`,
    card.voiceHold ? `<span class="sep">·</span><span class="stop">VOICE HOLD</span>` : '',
    card.nameUnverified ? `<span class="sep">·</span><span class="check">NAME</span>` : '',
    edited ? `<span class="sep">·</span><span class="edited">edited</span>` : '',
    `<span class="sep">·</span>`,
    `<span class="fit ${card.fit >= 70 ? 'hot' : card.fit >= 45 ? 'warm' : 'cold'}"`
      + ` title="${esc(card.fitWhy.join(' · ') || 'nothing matched the account')}">`
      + `${card.fit}</span>`,
    `<span class="len">${charsOf(card)} chars</span>`,
  ].join('');
}

function notesHtml(card) {
  const of = k => card.notes.filter(n => n.kind === k);
  let html = '';
  // Unsettled, and the desk could not decide. Loudest, never collapsed.
  for (const n of of('flag')) html += `<p class="flagline">${esc(n.full)}</p>`;
  // An ACCUSATION note arrives as an ordinary 'check' and was rendering at the
  // same weight as "group photo". Legal exposure gets its own line.
  for (const n of card.notes.filter(n => n.band === 'stop' && n.kind !== 'flag'))
    html += `<p class="flagline">${esc(n.full)}</p>`;
  // Questions for a human. The label is the part before the em dash; the rest
  // is one click away, because the full sentences were a wall.
  const checks = of('check').filter(n => n.band !== 'stop');
  if (checks.length) {
    const aboutWords = (n) => /roster\.json|transcription|spell|NAME THE SUBJECT|mis-?heard/i.test(n.full);
    html += `<ul class="checks">` + checks.map((n, i) =>
      `<li class="${aboutWords(n) ? 'word' : ''}" data-band="${n.band}">`
      + `<button type="button" data-rest="${i}">${esc(n.short)}</button>`
      + (n.full !== n.short ? `<span class="rest" hidden>${esc(n.full)}</span>` : '')
      + `</li>`).join('') + `</ul>`;
  }
  // Already corrected by the desk. A record, not a question.
  const fixed = of('fixed');
  if (fixed.length) {
    html += `<details class="fixed"><summary>${fixed.length} fixed</summary>`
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
  if (card.voiceHold) el.classList.add('voice-hold');
  if (card.nameUnverified) el.classList.add('name-check');
  if (state[card.id]) el.dataset.state = state[card.id];

  const shots = [0, 1].map(i => card.thumbs[i]
    ? `<figure><img src="${card.thumbs[i]}" alt="${esc(card.subjects[i] || '')}" data-i="${i}">`
      + `<figcaption>${esc(card.subjects[i] || 'no subject')}</figcaption></figure>`
    : `<div class="none">no image</div>`).join('');
  const photoNotes = card.notes.filter(n => n.kind === 'photo' || n.kind === 'aside');

  const t = card.at;
  const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), sec = Math.floor(t % 60);
  // "0:58" for 3493 seconds reads as fifty-eight seconds. Show the hour.
  const stamp = `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`;
  // Both hosts take seconds with the unit. Measured against a live partner
  // VOD: "?t=3493s" seeks to 3493, "?t=0h58m13s" seeks to 3493, and only a
  // bare unitless "?t=3493" is ignored. The timestamp was never why these
  // links failed — see vodGone below for what actually breaks them.
  // Back off two seconds, the way make_cards.py:72 and lib/format.ts:54 both
  // do. Twitch snaps to a keyframe and measurement says it snaps FORWARD, never
  // back (3493 landed at 3493, 5505 at 5506), so a link built on the exact start
  // opens at or after the first word and the quote begins mid-sentence. The
  // visible stamp above keeps the true start — only the link moves.
  //
  // Strip an existing query on the Twitch branch, as make_cards.py:72 does. No
  // VOD in today's batch carries one, but a url arriving with "?filter=archives"
  // would otherwise build "...?filter=archives?t=5505s", which Twitch ignores
  // silently — the one failure mode here that gives no error.
  const base = card.vod.includes('youtube') ? card.vod : card.vod.split('?')[0];
  const link = base + (card.vod.includes('youtube') ? '&t=' : '?t=')
    + Math.max(0, t - 2) + 's';
  // Twitch deletes a partner's past broadcasts after 60 days, and the deck
  // offered a confident "Hear it said" link to all of them regardless.
  // Measured 8 November: of the 21 distinct Twitch VODs across every batch on
  // disk, 0 still existed, while all 23 YouTube sources resolved. George
  // clicked one and got "unless you've got a time machine". A link the deck
  // knows is dead must not look alive.
  const ageDays = card.vodAgeDays;
  const vodGone = card.vod.includes('twitch.tv') && ageDays != null && ageDays > 60;
  const vodSoon = card.vod.includes('twitch.tv') && ageDays != null
                  && ageDays > 50 && ageDays <= 60;
  // The same question for the other host. A Twitch VOD dies of old age; a
  // YouTube link dies by pointing past the end of its own video, which happens
  // when the stored id is a Short or a trailer rather than the piece the audio
  // came from. vodSeconds is 0 when the desk does not know the length, and not
  // knowing must keep the link — the Twitch branch above makes the same choice.
  const ytLen = card.vodSeconds || 0;
  const vodPastEnd = ytLen > 0 && t >= ytLen;
  const clock = (s) => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');

  el.innerHTML = `
    <div class="meta">${metaHtml(card)}</div>
    <div class="draft">${draftHtml(card)}</div>
    <div class="shots">${shots}</div>
    ${photoNotes.length ? `<p class="photo-notes">${photoNotes.map(n => esc(n.full)).join(' · ')}</p>` : ''}
    ${notesHtml(card)}
    <div class="row">
      <button class="act go" ${card.voiceHold ? 'disabled' : ''}>Copy</button>
      <button class="act ed">Edit</button>
      <button class="act img">Images</button>
      <button class="act no">Reject</button>
      ${vodGone
        ? `<span class="vod gone" title="Twitch keeps a partner's VODs for 60 days; this one is ${Math.round(ageDays)} days old">VOD expired · ${stamp}</span>`
        : vodPastEnd
        ? `<span class="vod gone" title="The quote starts at ${stamp} but this video is only ${clock(ytLen)} long, so the stored source is not the one the audio came from">WRONG SOURCE · ${stamp} of ${clock(ytLen)}</span>`
        : `<a class="vod" href="${esc(link)}" target="_blank" rel="noopener" title="Hear it said">VOD ${stamp}${vodSoon ? ` · expires in ${Math.round(60 - ageDays)}d` : ''}</a>`}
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
    b.onclick = () => { const r = b.nextElementSibling; if (r) r.hidden = !r.hidden; };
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
  box.rows = Math.max(5, box.value.split('\n').length + 1);
  draft.replaceWith(box);
  const len = host.querySelector('.len');
  const paint = () => { len.textContent = `${weighted(box.value)} chars`; };
  box.oninput = paint;
  const commit = () => {
    if (box.value === card.text) delete edits[card.id]; else edits[card.id] = box.value;
    host.replaceWith(cardEl(card));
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
  box.innerHTML = `<img src="${src}" alt="${esc(caption)}"><p>${esc(caption || 'no subject')}</p>`;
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
    empty.textContent = query ? `Nothing matches “${query}”` : 'Nothing here';
    deck.appendChild(empty);
    paintTally();
    return;
  }

  let seen = null;
  shown.forEach(card => {
    if (grouped && card.speaker !== seen) {
      seen = card.speaker;
      const n = shown.filter(c => c.speaker === seen).length;
      const head = document.createElement('h2');
      head.className = 'group';
      head.textContent = `${seen || 'unknown stream'} · ${n}`;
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
  el.scrollIntoView({ block: 'nearest',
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

[['f-all','all'], ['f-todo','todo'], ['f-warn','warn']].forEach(([id, key]) => {
  document.getElementById(id).onclick = () => {
    filter = key;
    cursor = 0;
    document.querySelectorAll('.filter').forEach(b =>
      b.setAttribute('aria-pressed', String(b.id === id)));
    render();
  };
});

document.getElementById('sort').onchange = (e) => {
  sortBy = e.target.value; cursor = 0; savePrefs(); render();
};
document.getElementById('grouped').onchange = (e) => {
  grouped = e.target.checked; cursor = 0; savePrefs(); render();
};
document.getElementById('notes').onchange = (e) => {
  showNotes = e.target.checked; applyDisplay();
};
['cols', 'size', 'shot'].forEach(id => {
  document.getElementById(id).onchange = applyDisplay;
});
let findTimer = 0;
document.getElementById('find').oninput = (e) => {
  clearTimeout(findTimer);
  const value = e.target.value.trim().toLowerCase();
  findTimer = setTimeout(() => { query = value; cursor = 0; render(); }, 140);
};

loadPrefs();
applyDisplay();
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


def split_incomplete(cards: list[dict]) -> tuple[list[dict], str]:
    """The cards that have both images, and a line naming whose cards did not ("" when none).

    --only-complete used to drop them without a word. On 21 Dec 2026 a Rob Moore card from the
    Sentinels broadcast went that way (Riot hold only two-shots of him, and he has no Liquipedia page),
    and the deck said 244 rendered and 243 on the page with nothing in between.
    """
    kept = [card for card in cards if card.get("imagesComplete")]
    if len(kept) == len(cards):
        return kept, ""
    who: dict[str, int] = {}
    for card in cards:
        if not card.get("imagesComplete"):
            name = str(card.get("_streamer") or card.get("speaker") or "?")
            who[name] = who.get(name, 0) + 1
    return kept, (f"  {len(cards) - len(kept)} card(s) left out for want of two photos: "
                  + ", ".join(f"{name} x{count}" for name, count in sorted(who.items(), key=lambda kv: -kv[1])))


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
    parser.add_argument("--emit-json", default="",
                        help="also write the deck's cards as JSON. This is the "
                             "only durable, post-audit, post-filter record of "
                             "what the desk published — the HTML has been the "
                             "sole artefact until now.")
    parser.add_argument("--max-age-days", type=float, default=0,
                        help="drop cards whose credit line is older than this "
                             "(0 = no limit). A deck of last week's takes "
                             "reads as today's and the reader cannot tell.")
    args = parser.parse_args()

    data = json.loads(Path(args.batch).read_text(encoding="utf-8"))
    cards = data["quotes"]
    if args.only_complete:
        cards, note = split_incomplete(cards)
        if note:
            print(note)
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

    payload = card_payload(cards, args.thumb_width,
                           with_downloads=args.with_images)
    atomic_write_text(Path(args.out), _render(payload))
    size = Path(args.out).stat().st_size / 1_000_000
    print(f"wrote {args.out}: {len(cards)} cards, {size:.1f} MB")

    if args.emit_json:
        # Images stay OUT of the JSON. A card carries a 320px thumbnail and a
        # full 5:7 crop as base64, which is 99.7% of the deck's bytes — the
        # 9 November page is 118 MB for 143 cards. A board wants the words and
        # a URL, not the pixels; publishing the crops as files is the next step
        # and this field names them when it lands.
        light = [{k: v for k, v in card.items() if k not in ("thumbs", "files")}
                 for card in payload]
        atomic_write_text(Path(args.emit_json),
                          json.dumps({"cards": light, "count": len(light)},
                                     ensure_ascii=False, indent=1))
        kb = Path(args.emit_json).stat().st_size / 1000
        print(f"wrote {args.emit_json}: {len(light)} cards, {kb:.0f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
