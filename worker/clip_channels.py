#!/usr/bin/env python3
"""Curated clip channels as a fast lane into the desk.

    "they upload clips of streamers so sometimes you can parse these through
     before anything else"

Three channels re-cut the same streams the watcher already tracks, into 1-3
minute segments with the subject in the title:

    Zellsis On KC N4RRATE & Sentinels Issues In VCT 2026     2m12s
    FNS On 100T Destroying NRG and Making Champions          2m05s
    Sacy Praises NRG and Admits He's a Little JEALOUS        1m21s

WHY THIS IS WORTH HAVING. Measured: a clip downloads and transcribes in
**18 seconds**. A 5-hour VOD takes **74 minutes**. The editors of these
channels have already done the hardest part of the job — finding the moment
worth quoting — and they publish within hours of the stream.

WHAT IT DOES NOT REPLACE. A clip is second-hand:

  * The upload date is not the stream date. The credit line needs the DATE THE
    WORDS WERE SAID, and a clip only knows when it was posted. Cards from
    clips are stamped with the upload date and flagged, never guessed.
  * A clip can be from any streamer, including ones excluded from the roster
    for being unverifiable. The same English-only rule applies.
  * The channel chooses the cut. A 90-second clip can end mid-argument, and
    the desk's own gates still have to pass.

So this is a FAST LANE, not a replacement: it finds candidates cheaply, and
every one goes through exactly the same gates as a VOD quote.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

WORKER = Path(__file__).parent
REPO = WORKER.parent
sys.path.insert(0, str(WORKER))

import clip_subject  # noqa: E402
import live_watch as lw  # noqa: E402

# The interview and clip channels, newest first in priority. Set VQD_CLIP_CHANNELS to change
# them without touching code: "AloneVal,ValoCook,newsval,alotalksesports".
#
# PedroRomero1 was dropped on 9 November 2026 at George's instruction. This string is what an
# operator pastes into the Cloud Run job's env, so it is the list, not an example of one.
#
# 13 Nov 2026: the list lives in config/video_sources.json (worker/video_sources.py),
# shared with the Mac's fetcher; VQD_CLIP_CHANNELS still overrides it when set.
import video_sources  # noqa: E402

CHANNELS = video_sources.folders()
WORK_DIR = Path(os.environ.get("VQD_WORK_DIR", "/tmp"))

# Policy skips are only durable for the policy that made them. The first cloud
# pass marked 25 clips permanently seen because their descriptions lacked a
# credits line; once a safer title-based source fallback exists, those clips
# must receive exactly one new evaluation rather than stay buried forever.
#
# 3: clip_subject replaced the old resolver. The ledger in the bucket held 207
# skips, every one stamped 2, and 86 of them were the exact refusals the new
# resolver answers — "sideshow is not on the watched roster" ten times over, a
# caster the desk knows, rejected for not being a streamer it watches. Shipping
# the resolver without this bump would have left all of them buried and the fix
# would have looked like it did nothing. Re-admission is bounded by
# VQD_CLIP_MAX_AGE_DAYS, so only clips still inside the window are re-judged,
# and a clip the new code also refuses is simply re-stamped at 3.
#
# 4: clip_subject reads a speaker named later in the title ("... | Shanks REACTS to ...",
# "... JohnQT Explains") and three more speaking verbs (leaks, makes fun of, reaction to). Skips
# stamped 3 inside the window are judged again; one the new rules also refuse is re-stamped at 4.
#
# 5: team panels are credited answer by answer (panel_answers: a question naming one person, or
# the person naming himself; never voice), "The new FNATIC roster talks about..." reads as a team
# panel, and the roster has Rob Moore. Skips stamped 4 inside the window are judged again.
#
# 6: George, 18-19 Dec 2026: "you are missing like 90% of the content from the youtube videos ...
# you are too strict". Videos refused for naming several people, or nobody, are no longer refused:
# they are credited stretch by stretch from the text (multi_mode): a stretch whose words are in one
# streamer's own Twitch VOD and in no other transcript (stream_match), and in conversations a
# question that names the person answering. Skips stamped 5 inside the window are judged again.
#
# 7: 20 Dec 2026. More speaking verbs ("Demon1 Asks Chat Which CN Team He Should Join" went to the
# several-voices path and made no card), English only on the clip path, Shorts from 30 seconds, and
# the repeat check counts only cards that reached a deck. Skips stamped 6 inside the window are
# judged again, and so is a several-voices pass that credited nobody when its title now names one
# speaker (already_seen); every other finished clip stays finished.
CLIP_POLICY_VERSION = 7

# Per-answer attribution for panels (Sentinels' podcasts, press conferences, team interviews).
# VQD_PANEL_ATTRIBUTION=0 parks them as before. One panel a pass, after the single-speaker clips,
# because an hour-long podcast is about 20 minutes of work and $1.70 (18 Dec 2026).
PANEL_ATTRIBUTION = os.environ.get("VQD_PANEL_ATTRIBUTION", "1") == "1"
PANELS_PER_RUN = int(os.environ.get("VQD_PANELS_PER_RUN", "6"))
# Several-speaker videos the title cannot credit (compilations, reactions, two-person streams)
# go to the same per-stretch path. VQD_MULTI_ATTRIBUTION=0 refuses them as before.
MULTI_ATTRIBUTION = os.environ.get("VQD_MULTI_ATTRIBUTION", "1") == "1"
PANEL_MIN_SECONDS = int(os.environ.get("VQD_PANEL_MIN_SECONDS", "480"))

# Where clip state lives, so the same clip is never processed twice.
SEEN_PATH = Path.home() / "vqd-data" / "clips_seen.json"

# The cloud cannot fetch YouTube: every yt-dlp player client is refused as a bot from Google's addresses.
# George's Mac fetches new uploads instead (worker/youtube_inbox.py) and leaves the audio plus its
# metadata in the state bucket, which the job mounts. When this is set, the clip list, the description
# that decides the speaker, and the audio all come from there, and YouTube is never called.
INBOX = Path(os.environ["VQD_YOUTUBE_INBOX"]) if os.environ.get("VQD_YOUTUBE_INBOX") else None

# The deck is today's quotes. The Mac's first pass fetched every recent upload, so the 16 September deck
# carried clips of streams from 29 August: eight-day-old takes presented as this morning's. Only uploads
# from the last day are eligible; the rest stay in the inbox and age out.
CLIP_MAX_AGE_DAYS = int(os.environ.get("VQD_CLIP_MAX_AGE_DAYS", "1"))


def inbox_entries(channel: str) -> list[dict]:
    """Clip metadata the Mac left for this channel, newest upload first. Only clips whose audio arrived."""
    folder = INBOX / channel if INBOX else None
    if folder is None or not folder.is_dir():
        return []
    entries = []
    cutoff = (datetime.now(timezone.utc) - timedelta(days=CLIP_MAX_AGE_DAYS)).strftime("%Y%m%d")
    for path in folder.glob("*.json"):
        try:
            meta = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (meta.get("uploadDate") or "") < cutoff:
            continue
        if meta.get("id") and meta.get("audio") and (folder / meta["audio"]).is_file():
            meta["_folder"] = str(folder)
            entries.append(meta)
    entries.sort(key=lambda m: (m.get("uploadDate") or "", m.get("fetchedAt") or ""), reverse=True)
    return entries


def iso_upload_date(raw: str) -> str:
    """yt-dlp's YYYYMMDD as YYYY-MM-DD, or '' when it is not a real date."""
    try:
        return datetime.strptime(str(raw).strip(), "%Y%m%d").date().isoformat()
    except ValueError:
        return ""


def inbox_meta(video_id: str) -> dict:
    """The Mac's metadata for one clip, or {} when there is no inbox copy."""
    if INBOX is None:
        return {}
    for path in INBOX.glob(f"*/{video_id}.json"):
        try:
            meta = json.loads(path.read_text())
        except (OSError, ValueError):
            return {}
        meta["_folder"] = str(path.parent)
        return meta
    return {}


def stage_inbox_audio(video_id: str, url: str) -> None:
    """Put the Mac's audio where download_audio looks first, so transcription never calls YouTube."""
    meta = inbox_meta(video_id)
    if not meta.get("audio"):
        return
    source = Path(meta["_folder"]) / meta["audio"]
    if not source.is_file():
        return
    from audio import AUDIO_CACHE, _cache_key
    AUDIO_CACHE.mkdir(parents=True, exist_ok=True)
    target = AUDIO_CACHE / f"{_cache_key(url, None, None)}{source.suffix}"
    if not target.exists():
        shutil.copyfile(source, target)

# A clip shorter than this rarely contains a complete thought; longer than
# this is usually a full segment or a compilation, not a single take.
MIN_CLIP_SECONDS = 45
MAX_CLIP_SECONDS = int(os.environ.get("VQD_MAX_CLIP_SECONDS", "1200"))
# A YouTube Short is already cut to one answer, so it is judged from 30 seconds: about 80 words,
# enough for a three-line card. 20 Dec 2026: the Shorts tabs held "Valyn Talks About Joining
# FNATIC" (31 s) and "Sliggy On Lukxo Chamber vs Neon Chamber" (31 s), both under the clip floor.
MIN_SHORT_SECONDS = int(os.environ.get("VQD_MIN_SHORT_SECONDS", "30"))


# X video posts (George, 21 Dec 2026: yes to X videos). worker/x_inbox.py copies the VAL Board's
# into youtube/x-<account>/ and they are read here like any clip channel, with three differences:
# the speaker comes only from the post's words or its account (clip_subject.resolve_x, never the
# title rules, which read "NIZ gets the 1V4 clutch" as NIZ talking), X's own language tag must be
# English or none, and a team's interview cut is judged from 20 seconds (about 50 words). The board
# keeps 3-120 s videos; measured 16-20 Dec, its English interview posts ran 21-84 s.
from x_inbox import MIN_SECONDS as MIN_X_SECONDS, english_tag  # noqa: E402  (one rule for both)
# At most this many X posts transcribed a day, so the feed stays under $0.50 a day. Measured 21 Dec
# 2026 on a 67-second post: $0.063 (Whisper $0.007, selection $0.026, second pass $0.030); a 120 s
# post is about $0.08, so five is $0.40 at worst. Measured 16-20 Dec: about one a day passes the
# speaker rule, so the cap is headroom, not a queue.
X_PER_DAY = int(os.environ.get("VQD_X_PER_DAY", "5"))


def is_x(clip: dict) -> bool:
    return clip.get("platform") == "x"


def min_seconds(clip: dict) -> int:
    """The shortest upload worth judging: a Short (the Mac marks it) is cut tighter than a clip."""
    if is_x(clip):
        return MIN_X_SECONDS
    return MIN_SHORT_SECONDS if clip.get("short") else MIN_CLIP_SECONDS

# The speaker is taken from the CREDITS line in the description, which points
# at the original channel. Titles are unreliable — "FNS on Sacy" names two.
CREDIT_TWITCH = re.compile(r"twitch\.tv/([A-Za-z0-9_]+)", re.I)
CREDIT_YOUTUBE = re.compile(r"youtube\.com/@([A-Za-z0-9_-]+)", re.I)

# Channel self-references that are not the speaker. A pro's own channel (a source with an
# owner, config/video_sources.json) is the opposite: its name IS a speaker, so a clipper's
# "Credits: https://www.twitch.tv/zellsis" still names Zellsis after his own channel became a
# source on 19 Dec 2026.
NOT_A_SPEAKER = ({c.lower() for c in CHANNELS if not clip_subject.channel_owner(c)}
                 | {"ris3v", "aloneval"})

# Compilation titles explicitly name more than one voice. The credits only name
# the host stream, so processing these would silently attribute everyone to the
# first/credited person.
MULTI_SPEAKER_TITLE = re.compile(r"(?:&|\band\b)\s+streamers?\b", re.I)
TITLE_SPEAKING_VERB = re.compile(
    r"^\s*(?:🚨\s*)?(?P<prefix>.{1,100}?)\s+"
    r"(?:on\b|talks?\b|explains?\b|shares?\b|reveals?\b|thinks?\b|says?\b|"
    r"praises?\b|admits?\b|gets?\b|becomes?\b|breaks?\b|reacts?\b|"
    r"calls?\b|names?\b|picks?\b|wants?\b|regrets?\b|discuss\w*\b|"
    r"ranks?\b|predicts?\b|advice\b|plans?\b|before\b|"
    r"opens?\s+up\b|takes?\s+(?:a\s+)?look\b|talking\b)",
    re.I,
)

# The clip editors have already selected a topic. This score determines which
# clips consume the bounded pre-pass first; it never certifies a quote or
# bypasses transcript/attribution gates.
EDITORIAL_TOPIC_SIGNALS = [
    (re.compile(r"\b(?:advice|tips?|coaching|aspiring pro|pro players?)\b", re.I), 8),
    (re.compile(
        r"\b(?:matchups?|top contenders?|qualif\w*|making champions|"
        r"champions|VCT|playoffs?|roster|careers?|format|contract|signing)\b",
        re.I,
    ), 6),
    (re.compile(
        r"\b(?:map pool|map rotation|map design|meta|patch|balance|nerf|buff|"
        r"ranked system|matchmaking|agent)\b",
        re.I,
    ), 6),
    (re.compile(r"\b(?:before|preview)\b.{0,30}\b(?:vs\.?|match)\b", re.I), 4),
    (re.compile(r"\b(?:destroy\w*|beat\w*|issues?|drama|prime)\b", re.I), 3),
]
LOW_VALUE_TITLE_SIGNALS = [
    (re.compile(r"\btryhards?\b.{0,35}\bevery game\b", re.I), -8),
    (re.compile(r"\b(?:pushup|food|mouse|setup)\b.{0,20}\b(?:challenge|review)?\b", re.I), -6),
    (re.compile(r"\b(?:watches|reacts?)\b", re.I), -1),
]


def has_multiple_speakers(title: str) -> bool:
    text = title or ""
    if MULTI_SPEAKER_TITLE.search(text):
        return True
    match = TITLE_SPEAKING_VERB.match(text)
    if not match:
        return False
    prefix = match.group("prefix")
    return bool(re.search(r"(?:&|\band\b)", prefix, re.I))


def topic_score(title: str) -> int:
    text = title or ""
    return sum(
        weight
        for pattern, weight in [*EDITORIAL_TOPIC_SIGNALS, *LOW_VALUE_TITLE_SIGNALS]
        if pattern.search(text)
    )


def curated_topic_title(title: str) -> str:
    clean = " ".join((title or "").split())[:240]
    return f"CURATED CLIP TOPIC: {clean}"


# A compilation of watch parties: the names in its title are the players on screen, so a name
# said in it is somebody watching, not a question put to him. Only the stream match credits it.
COMPILATION_TITLE = re.compile(
    r"\bstreamers?\b|\b\d+\s+(?:minutes?|mins?)\s+of\b|\bmoments\b|\bboth\s+pov\b|\bpovs?\b",
    re.I)
# What a reaction compilation reacts to. A match plays the casters on every watch party, so
# their words are in several VODs and credit nobody. An interview, a video or a stream is
# usually on ONE reactor's stream, where its words would pass for his: those stay refused.
REACTS_TO_MEDIA = re.compile(
    r"\breact(?:s|ing|ion|ions)?\s+to\b.{0,80}?\b(?:interviews?|comments?|videos?|podcasts?|"
    r"streams?|tweets?|posts?|vlogs?|documentar(?:y|ies)|trailers?|speech|statements?|"
    r"announcements?|messages?)\b", re.I)


REACTION_TITLE = re.compile(r"\breact(?:s|ing|ion|ions)?\b|\bwatch\s*-?party\b|\bco-?stream", re.I)
SHARED_AUDIO_SHARE = float(os.environ.get("VQD_SHARED_AUDIO_SHARE", "0.3"))


CASTERS_NOT_CHECKED = ("casters not checked — no other streamer's VOD or broadcast the desk holds "
                       "covers this match, so a caster's line in the quote could not be told apart "
                       "from his own")


def drop_shared_audio(quotes: list[dict], transcript: Path, clip: dict, login: str,
                      with_coverage: bool = False):
    """The quotes whose words are the speaker's own, and how many were not.

    A quote goes when at least SHARED_AUDIO_SHARE of its words also sit in a transcript that is
    not the speaker's own VOD (stream_match.shared_words). Text only: nothing listens to a voice.
    With `with_coverage`, also whether anything held covers what he was watching at all: when no
    word of the clip is in any other VOD or original video, the check had nothing to compare.
    """
    def done(kept, gone, covered):
        return (kept, gone, covered) if with_coverage else (kept, gone)

    if not quotes:
        return done(quotes, 0, True)
    try:
        import stream_match
        from panel_answers import _same_person
        words = json.loads(Path(transcript).read_text()).get("words") or []
        flags = stream_match.shared_words(words, WORK_DIR, clip.get("uploadDate") or "", clip["id"],
                                          lambda owner: _same_person(owner, login))
    except Exception as exc:  # noqa: BLE001 - a failed check keeps the quotes, as before it existed
        log(f"    shared-audio check failed ({' '.join(str(exc).split())[:120]}); quotes kept")
        return done(quotes, 0, True)   # no note: the check did not run, as before it existed
    kept = []
    for q in quotes:
        lo, hi = float(q.get("startSeconds") or 0), float(q.get("endSeconds") or 0)
        mine = [flags[i] for i, w in enumerate(words) if lo - 0.05 <= float(w.get("start") or 0) <= hi + 0.05]
        if mine and sum(mine) / len(mine) >= SHARED_AUDIO_SHARE:
            continue
        kept.append(q)
    return done(kept, len(quotes) - len(kept), any(flags))


def drop_twitch_repeats(quotes: list[dict], clip: dict, login: str) -> tuple[list[dict], list]:
    """The quotes that are not already a card on a deck of the last seven days.

    A card is what reached a deck, not what a Twitch batch cut. George, 20 Dec 2026: a clip whose
    stream the desk did not read, or read and shipped nothing from, must still make its card. The
    old check also matched every quote in the speaker's own Twitch batches, and about 95 in 100 of
    those never reach a deck (2,358 cut, 115 on the 14-20 Dec decks), so the clip lost a line no
    deck carried. A Twitch quote still waiting for the next deck goes into the same collect as this
    clip, and collect_batches keeps one of the two (its shared-phrase check). Only when no deck can
    be read at all do the Twitch batches stand in, so a network failure cannot ship a repeat.
    """
    if not quotes:
        return quotes, []
    try:
        import stream_match
        from panel_answers import _phrases, deck_cards, twitch_cards
        cards = deck_cards()
        if not cards:
            lo, hi = stream_match.vod_window(clip.get("uploadDate") or "", stream_match.newest_vod_id(WORK_DIR))
            cards = twitch_cards(WORK_DIR, login, lo, hi)
            log("    no deck readable; checking repeats against the Twitch batches instead")
    except Exception as exc:  # noqa: BLE001 - a failed check keeps the quotes, as before it existed
        log(f"    repeat check failed ({' '.join(str(exc).split())[:120]}); quotes kept")
        return quotes, []
    kept, repeats = [], []
    for q in quotes:
        mine = _phrases(q.get("verbatimQuote", ""))
        where = next((w for w, other in cards if mine & other), None)
        if where:
            repeats.append((q, where))
        else:
            kept.append(q)
    return kept, repeats


def not_english(text: str) -> str:
    """Why this text is not English, or "" (transcribe.transcript_language_warning's rules)."""
    from transcribe import transcript_language_warning
    return transcript_language_warning(text or "") or ""


def quote_not_english(text: str) -> bool:
    """One quote in another language: another script, or Portuguese/Spanish function words.

    transcript_language_warning only judges 40 words or more, and a card is often fewer, so this
    reads the same two signals with a floor a card clears: three of the function words English never
    uses, at more than one word in twelve.
    """
    from transcribe import _ROMANCE_MARKERS, _SCRIPTS
    body = text or ""
    letters = re.findall(r"[^\W\d_]", body, re.UNICODE)
    if letters and any(len(re.findall(f"[{ranges}]", body)) / len(letters) > 0.05
                       for ranges in _SCRIPTS.values()):
        return True
    tokens = [t.lower() for t in re.findall(r"[^\W\d_]+", body, re.UNICODE)]
    hits = sum(1 for t in tokens if t in _ROMANCE_MARKERS)
    return len(tokens) >= 8 and hits >= 3 and hits / len(tokens) > 1 / 12


def transcript_text(transcript: Path) -> str:
    try:
        words = json.loads(transcript.read_text()).get("words") or []
    except (OSError, ValueError, AttributeError):
        return ""
    return " ".join(str(w.get("text") or "") for w in words if isinstance(w, dict))


def english_only(quotes: list[dict], transcript: Path) -> tuple[list[dict], str]:
    """George, 18 Dec 2026: English only. The quotes of a clip that is not English leave here.

    The warning was already computed and written into the batch, and the cards shipped anyway:
    LEV lukxo's Portuguese clip on newsval made two cards, one on the 18 Dec deck and still on the
    desk two days later. A clip whose transcript is not English makes no card; in an English clip,
    a quote that is not English on its own (a Portuguese trailer, a caster feed) leaves alone.
    """
    if not quotes:
        return quotes, ""
    reason = not_english(transcript_text(transcript))
    if reason:
        return [], f"{len(quotes)} quote(s) dropped, not English: {reason[:120]}"
    kept = [q for q in quotes if not quote_not_english(q.get("verbatimQuote", ""))]
    gone = len(quotes) - len(kept)
    return kept, (f"{gone} quote(s) dropped, not English on their own" if gone else "")


def multi_mode(refusal: str, title: str) -> str:
    """How a refused clip can still be credited from its text, or "" when it cannot.

      "compilation"   watch-party compilations: the stream match only
      "conversation"  everything else: a question naming who answers, and the stream match
      "named"         a conversation reacting to an interview or a video: questions only, since
                      that video's words sit in the reactor's own VOD and would pass for his

    Only the two refusals about WHO is talking are reopened (several people named, or nobody).
    A reaction to another creator's video stays refused, and so does a compilation reacting to
    one: neither a name nor the stream match can tell that video's voice from the reactor's.
    """
    if not MULTI_ATTRIBUTION or not refusal:
        return ""
    if not (refusal.startswith("multiple speakers") or refusal.startswith("nothing in the title")):
        return ""
    media = bool(REACTS_TO_MEDIA.search(title or ""))
    if COMPILATION_TITLE.search(title or ""):
        return "" if media else "compilation"
    return "named" if media else "conversation"


def own_upload_title(title: str) -> str:
    """The title a pro's upload to his OWN channel is read under.

    Not a curated clip: a clipper cuts the talking out of a stream, so the clip
    gates relax ranked chatter, run-ons and claim-free lines (pipeline.
    clip_gates_relaxed). A pro's own channel holds his whole videos, gameplay and
    all, like his Twitch VOD, so it gets the Twitch gates and the ordinary prompt.
    """
    clean = " ".join((title or "").split())[:240]
    return f"OWN CHANNEL UPLOAD: {clean}"


def candidate_priority(entry: dict) -> tuple[int, int, int, int, int]:
    """Topic first, then speaker priority, source order, recency, and duration."""
    clip = entry.get("clip") or {}
    channel = str(clip.get("channel") or "")
    try:
        channel_rank = CHANNELS.index(channel)
    except ValueError:
        channel_rank = len(CHANNELS)
    return (
        -topic_score(clip.get("title") or ""),
        lw.priority_rank(entry.get("host") or ""),
        channel_rank,
        int(clip.get("position", 10_000)),
        -int(clip.get("seconds") or 0),
    )


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def load_seen() -> dict:
    try:
        return json.loads(SEEN_PATH.read_text())
    except (OSError, ValueError):
        return {}


def save_seen(seen: dict) -> None:
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SEEN_PATH.with_name(SEEN_PATH.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(seen, indent=1))
    tmp.replace(SEEN_PATH)


def already_seen(clip: dict, seen: dict) -> bool:
    """True unless a prior policy skip has become eligible under current bounds."""
    record = seen.get(clip.get("id"))
    if not isinstance(record, dict):
        return record is not None
    if record.get("skipped") == "duration" and (
        min_seconds(clip) <= int(clip.get("seconds") or 0) <= MAX_CLIP_SECONDS
    ):
        seen.pop(clip.get("id"), None)
        return False
    if record.get("skipped") == "duration":
        return True
    if (record.get("skipped")
            and record.get("policyVersion") != CLIP_POLICY_VERSION):
        seen.pop(clip.get("id"), None)
        return False
    # A several-voices pass that credited nobody, judged under an older policy whose title now
    # names one speaker: the new verbs read it ("Demon1 Asks Chat ..."), so it is read once more
    # as his clip. Only uploads inside the window are listed, so this is a handful: one 98-second
    # AloneVal clip when policy 7 went in.
    if (record.get("login") == "multi" and not record.get("cards")
            and record.get("policyVersion") != CLIP_POLICY_VERSION
            and clip_subject.resolve(clip.get("channel", ""), clip.get("title", ""), "").handle):
        seen.pop(clip.get("id"), None)
        return False
    return True


def ytdlp(args: list[str], timeout: int = 120) -> str:
    proc = subprocess.run(
        ["yt-dlp", "--js-runtimes", "node", *args],
        capture_output=True, text=True,
                          timeout=timeout, check=False)
    if proc.returncode != 0:
        detail = " ".join((proc.stderr or "").split())[:180] or "unknown error"
        raise RuntimeError(f"yt-dlp failed ({proc.returncode}): {detail}")
    return proc.stdout


def recent_clips(channel: str, limit: int = 15) -> list[dict]:
    """Newest uploads with the metadata needed to judge them."""
    if INBOX is not None:
        return [{"id": m["id"], "seconds": int(float(m.get("seconds") or 0)),
                 "title": m.get("title", ""), "channel": channel, "position": position,
                 # YYYYMMDD from yt-dlp. inbox_entries already filters on it; the card
                 # needs it too, because the Quote Desk keeps a YouTube card up for
                 # three days counted from the upload (board/refresh.py with_carry).
                 "uploadDate": m.get("uploadDate") or "",
                 # Set by the Mac for non-YouTube sources; process_clip falls back to YouTube.
                 **({"url": m["url"]} if m.get("url") else {}),
                 # Set by the Mac for an upload from the Shorts tab (min_seconds).
                 **({"short": True} if m.get("short") else {}),
                 # Set by worker/x_inbox.py for an X post: who posted it, X's language tag, the
                 # post's own words (the speaker is read from them, clip_subject.resolve_x).
                 **{k: m[k] for k in ("platform", "account", "lang", "text", "postedAt",
                                      "originalAuthor") if m.get(k)}}
                for position, m in enumerate(inbox_entries(channel)[:limit])]
    raw = ytdlp(["--flat-playlist", "--playlist-end", str(limit),
                 "--print", "%(id)s\t%(duration)s\t%(title)s",
                 f"https://www.youtube.com/@{channel}/videos"])
    out = []
    for position, line in enumerate(raw.strip().splitlines()):
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        vid, duration, title = parts
        try:
            seconds = int(float(duration))
        except (TypeError, ValueError):
            seconds = 0
        out.append({"id": vid, "seconds": seconds, "title": title,
                    "channel": channel, "position": position})
    return out


# A title naming someone OTHER than the credited channel means the clip is of
# a guest, not the host.
#
# The credits line says whose STREAM it came from, never who is talking.
# AloneVal credits twitch.tv/zellsis on all four of these:
#
#     Zellsis On KC N4RRATE & Sentinels Issues     <- zellsis speaking
#     Kaplan On What If M80 vs SEN Actually...     <- Kaplan, a guest
#     Coach Immi Talks About Cloud9 Issues         <- Immi, a guest
#     C9 Immi and Zellsis Regret Not Keeping...    <- both, unattributable
#
# Taking the credit line as the speaker would have put Kaplan's and Immi's
# words in zellsis's mouth — the same error as attributing a caster to a
# watch-party streamer, and the worst mistake this desk can make.
TITLE_SPEAKER = re.compile(
    # An optional role word first: "Coach Immi Talks About..." is Immi, and
    # matching "Coach" as the name let a guest through as the host.
    r"^\s*(?:🚨\s*)?"
    r"(?:(?:coach|igl|c9|sen|nrg|100t|eg|g2|kc|prx|t1|drx|loud|mibr|furia|"
    r"lev|kru|fnc|team|ex|former|pro)\s+)*"
    r"(?P<name>[A-Za-z0-9_\.]+)\s+"
    r"(?:on\b|talks?\b|explains?\b|shares?\b|reveals?\b|thinks?\b|says?\b|"
    r"praises?\b|admits?\b|gets?\b|becomes?\b|breaks?\b|reacts?\b|"
    r"calls?\b|names?\b|picks?\b|wants?\b|regrets?\b|advice\b|"
    r"plans?\b|before\b|opens?\s+up\b|takes?\s+(?:a\s+)?look\b|"
    r"talking\b)",
    re.I,
)


def canonical_handle(name: str) -> str:
    """Resolve a Twitch login or a title name to the roster's own spelling.

    Twitch logins and roster handles differ — gofns/FNS, shanks_ttv/shanks,
    s0mcs/s0m — and the desk already keeps that mapping in HANDLE_ALIASES.
    Comparing raw strings rejected every FNS clip because the title says "FNS"
    and the credits URL says "gofns".
    """
    lowered = (name or "").strip().lower()
    if not lowered:
        return ""
    try:
        from image_roster import HANDLE_ALIASES
        lowered = HANDLE_ALIASES.get(lowered, lowered).lower()
    except ImportError:
        pass
    from editorial import find_person
    person = find_person(lowered)
    return person.handle.lower() if person is not None else lowered


def speaker_from_title(title: str) -> str:
    """The name the clip's own title says is talking, lowercased, or ''."""
    match = TITLE_SPEAKER.match(title or "")
    return match.group("name").lower() if match else ""


def speaker_from_description(video_id: str) -> tuple[str, str]:
    """(login, evidence) parsed from the credits line, or ('', reason).

    The description carries an explicit credit — "Credits:
    https://www.twitch.tv/zellsis" — which is the only trustworthy speaker
    signal. A title like "FNS On LOUD Destroying G2" names two parties and
    cannot say which one is talking.
    """
    meta = inbox_meta(video_id)
    desc = meta["description"] if "description" in meta else ytdlp(
        ["--print", "%(description)s", f"https://www.youtube.com/watch?v={video_id}"])
    for pattern in (CREDIT_TWITCH, CREDIT_YOUTUBE):
        for match in pattern.finditer(desc):
            login = match.group(1).lower()
            if login in NOT_A_SPEAKER:
                continue
            return login, match.group(0)
    # Say WHY, precisely. "no speaker" was reported for Sacy clips credited to
    # kick.com/sacy and @valesportsbr — the speaker is perfectly clear, the
    # source is a platform this desk does not read. Those two are correctly
    # skipped (Portuguese, unverifiable) but the log implied a parse failure.
    other = re.search(r"credits?:\s*(\S+)", desc, re.I)
    if other:
        return "", f"credited to {other.group(1)[:40]} — not a source we read"
    return "", "no credits line naming a source channel"


def resolve_speaker(name: str, is_guest: bool) -> tuple[str, str]:
    """Accept a speaker, or explain the refusal.

    A HOST must be on the watched roster — that list is the editorial decision
    about whose streams this desk covers.

    A GUEST is judged differently and much more permissively. Kaplan, Immi and
    other guests appearing on a watched stream are exactly the variety the
    deck wants, and they were being thrown away because they are not
    themselves watched streamers. Any name that resolves to a real person is
    accepted; an unknown name is still accepted, flagged, because the clip
    channel plainly knows who it recorded and the editor can check.

    The one hard rule that survives: the words must be checkable, and these
    channels publish English clips, so the non-English roster exclusion does
    not apply to a guest speaking English on an English stream.
    """
    from editorial import find_person

    if not is_guest:
        watched = {w.lower(): w for w in lw.watched_logins()}
        canonical = canonical_handle(name)
        for login, original in watched.items():
            if canonical_handle(login) == canonical:
                return original, ""
        return "", f"{name} is not on the watched roster"

    person = find_person(canonical_handle(name)) or find_person(name)
    if person is not None:
        return person.handle, ""
    return name, ""          # unknown guest: keep it, the editor decides


def resolve_to_roster(login: str) -> tuple[str, str]:
    """Map a credited channel to a watched streamer, or explain the refusal."""
    watched = {w.lower(): w for w in lw.watched_logins()}
    if login in watched:
        return watched[login], ""
    # Twitch and YouTube handles differ: shanks_ttv vs Shanks, gofns vs FNS.
    from editorial import find_person
    person = find_person(login)
    if person is not None:
        for candidate, canonical in watched.items():
            other = find_person(candidate)
            if other is not None and other.handle == person.handle:
                return canonical, ""
        return "", f"{person.handle} is not on the watched roster"
    return "", f"{login} does not resolve to a known player"


def x_candidate(clip: dict, seen: dict) -> dict | None:
    """The queue entry for an X post, or None with the reason recorded in `seen`.

    English by X's tag first (the post's words), then the speaker from the post or its account.
    Neither costs anything; only a post that passes both is transcribed. A post that names nobody
    is not sent to the several-voices path the YouTube clips have: a team's video of a round is
    the casters, and nothing in a post can credit them stretch by stretch.
    """
    account = clip.get("account") or clip.get("channel", "")
    lang = str(clip.get("lang") or "").lower()
    if not english_tag(lang):
        reason = f"not English: X marks the post '{lang}'"
    else:
        subject = clip_subject.resolve_x(account, clip.get("text") or clip.get("title") or "")
        if subject.handle:
            notes = [f"X post by @{account} names {subject.handle} as the speaker "
                     f"({subject.evidence[:90]}); listen before posting", *subject.notes]
            if clip.get("originalAuthor"):
                notes.append(f"the video is @{clip['originalAuthor']}'s, posted again by @{account}")
            return {"clip": clip, "speaker": subject.login or subject.handle, "host": "",
                    "is_guest": False, "source_host_unverified": False,
                    "subject_basis": subject.basis, "subject_notes": notes, "x": True}
        reason = subject.refusal
    log(f"  skip ({reason}) @{account} {clip['title'][:44]}")
    seen[clip["id"]] = {"skipped": reason, "policyVersion": CLIP_POLICY_VERSION}
    return None


def x_done_today(seen: dict, now: datetime | None = None) -> int:
    """X posts transcribed since midnight UTC, for X_PER_DAY."""
    day = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    return sum(1 for r in seen.values()
               if isinstance(r, dict) and r.get("platform") == "x" and str(r.get("at") or "").startswith(day))


def process_clip(clip: dict, login: str, deadline: float,
                 host: str = "", source_host_unverified: bool = False,
                 notes: list[str] | None = None
                 ) -> tuple[bool, int]:
    """Transcribe and select one clip. Returns (ok, cards).

    `host` is set when the speaker is a GUEST on someone else's stream, so the
    card records both: the byline belongs to the guest, the provenance to the
    stream it came from.
    """
    # The Mac records the page it fetched; a YouTube id is the old default.
    # TikTok, Twitch clips and Kick (13 Nov) have no YouTube URL, and the
    # audio cache is keyed by URL, so the same string must be used throughout.
    url = clip.get("url") or f"https://www.youtube.com/watch?v={clip['id']}"
    stage_inbox_audio(clip["id"], url)
    transcript = WORK_DIR / f"n-clip-{clip['id']}.json"
    cards = WORK_DIR / f"c-clip-{clip['id']}.json"
    remaining = int(deadline - time.monotonic())
    if remaining < 60:
        return False, 0

    # A clip is not a stream and carries its own budget. CHUNK_SECONDS is 1170
    # (19.5 min), so an eight-minute interview is one chunk with one chunk's cap.
    #
    # The cap was not what kept clip yield low. Measured 9 November on 132 clips,
    # 3 reached it and the median proposed 5; three filters caused 81% of the
    # rejections, which is what VQD_CLIP_GATES and the second pass address.
    # Twitch is untouched.
    env = os.environ.copy()
    env["MAX_PROPOSALS_PER_CHUNK"] = os.environ.get("VQD_CLIP_MAX_PROPOSALS", "30")
    env["MAX_QUOTES_PER_VOD"] = os.environ.get("VQD_CLIP_MAX_QUOTES", "30")
    own_channel = bool(clip_subject.channel_owner(clip.get("channel", "")))
    curated_title = (own_upload_title(clip["title"]) if own_channel
                     else curated_topic_title(clip["title"]))
    steps = [
        ([sys.executable, str(WORKER / "pipeline.py"), url,
          "--streamer", login, "--title", curated_title,
          "--save-transcript", str(transcript)],
         "transcribe"),
        ([sys.executable, str(WORKER / "pipeline.py"), url,
          "--streamer", login, "--title", curated_title, "--dry-run",
          "--from-transcript", str(transcript), "--output", str(cards)],
         "select"),
    ]
    for cmd, label in steps:
        proc = subprocess.run(cmd, cwd=str(REPO), capture_output=True,
                              text=True, env=env, check=False,
                              timeout=max(60, remaining))
        if proc.returncode != 0:
            tail = [l for l in (proc.stdout + proc.stderr).splitlines()
                    if any(w in l.lower() for w in ("error", "failed", "exceed"))]
            log(f"    {label} failed: {' | '.join(tail[-2:]) or 'unknown'}")
            return False, 0

    try:
        payload = json.loads(cards.read_text())
    except (OSError, ValueError):
        return False, 0

    # The second pass reads a clip again with the dense clip prompt; a pro's own upload is
    # read once, under the Twitch rules, like his VOD.
    if os.environ.get("VQD_CLIP_SECOND_PASS") == "1" and not own_channel:
        payload["quotes"] = second_pass(
            payload.get("quotes", []), url, login, curated_title, transcript,
            env, max(60, int(deadline - time.monotonic())))

    payload["quotes"], foreign = english_only(payload.get("quotes", []), transcript)
    if foreign:
        log(f"    {foreign}")

    # A reaction clip credited to one streamer carries what he was watching. Quotes made of words
    # that are also in another streamer's VOD (the casters) or in another video (the interview he
    # played) are not his, so they leave before the byline is set.
    if REACTION_TITLE.search(clip.get("title") or ""):
        payload["quotes"], gone, covered = drop_shared_audio(payload.get("quotes", []), transcript,
                                                             clip, login, with_coverage=True)
        if gone:
            log(f"    {gone} quote(s) dropped: their words are also in another VOD or video "
                f"(the broadcast, or the video being reacted to)")
        if not covered:
            # Nothing the desk holds carries the match he is watching, so a caster's line inside
            # one of these quotes could not be found. The editor decides; three words on the deck.
            for quote in payload.get("quotes", []):
                quote.setdefault("_warnings", []).append(CASTERS_NOT_CHECKED)
    elif is_x(clip):
        # An X post's video is often cut from a broadcast: words that are also in a VOD or video the
        # desk holds (the casters, a watch party) are not the named speaker's. No note when nothing
        # covers it, which is every interview: the post itself names who is talking.
        payload["quotes"], gone = drop_shared_audio(payload.get("quotes", []), transcript, clip, login)
        if gone:
            log(f"    {gone} quote(s) dropped: their words are also in another VOD or video")
    # A clip of a stream the desk reads repeats that stream's Twitch cards: those words were a
    # card already, so the clip adds only what the Twitch pass did not take.
    if os.environ.get("VQD_STREAM_REPEATS", "drop") == "drop":
        payload["quotes"], repeats = drop_twitch_repeats(payload.get("quotes", []), clip, login)
        for q, where in repeats:
            log(f"    repeat dropped (already a card from {where}): {q.get('verbatimQuote', '')[:70]}")

    # Stamp the provenance. A clip's upload date is NOT the date the words
    # were said, and the credit line on a card must not imply otherwise.
    for quote in payload.get("quotes", []):
        quote["streamTitle"] = clip["title"]
        quote["sourceKind"] = "clip"
        quote["clipChannel"] = clip["channel"]
        if is_x(clip):
            # The account that posted it, as the card's source names it ("[@Sentinels on X, Dec 20]",
            # source_credit.credit_line reads the date off the post's id).
            quote["clipChannel"] = f"@{clip.get('account') or clip['channel']}"
            quote["clipPlatform"] = "x"
            quote["clipPostedAt"] = clip.get("postedAt") or ""
        quote["clipTitle"] = clip["title"]
        quote["clipUrl"] = url
        # When the DESK cut this, which is the only date it can vouch for.
        # The clip's upload date is not the stream date, and ageing the deck
        # on the credit line dropped 17 of 18 clip cards as "stale".
        quote["cutAt"] = datetime.now(timezone.utc).isoformat()
        # When the clip went up, as YYYY-MM-DD. Not the stream date and not used
        # to age the card (cutAt does that): the Quote Desk counts its three-day
        # YouTube window from it. A YouTube card carries no closing
        # "[Source, Mon DD]" line, because the cloud cannot ask YouTube for the
        # date, so this was the date the desk had nowhere to read.
        uploaded = iso_upload_date(clip.get("uploadDate") or "")
        if uploaded:
            quote["clipUploaded"] = uploaded
        quote.setdefault("_warnings", []).append(
            f"from a {clip.get('account') or clip['channel']} clip — the stream date is unknown, so "
            f"the credit line shows the clip's upload date")
        for note in notes or []:
            if note not in quote["_warnings"]:
                quote["_warnings"].append(note)
        if source_host_unverified:
            quote["sourceHostUnverified"] = True
            quote["voiceUnverified"] = True
            quote.setdefault("_warnings", []).append(
                "original stream host unavailable — byline comes from a single "
                "watched speaker named in the curated clip title; verify the "
                "voice before publishing")
        if host:
            # A guest's words, said on someone else's stream. Both facts
            # matter: the byline is the guest's, and the editor should know
            # the quote came off the host's broadcast.
            quote["guestOn"] = host
            quote.setdefault("_warnings", []).append(
                f"guest appearance — {login} speaking on {host}'s stream; "
                f"check the clip before publishing the byline")
    cards.write_text(json.dumps(payload, indent=1))
    return True, len(payload.get("quotes", []))


def process_panel(clip: dict, team: str, description: str, deadline: float, mode: str = ""
                  ) -> tuple[bool, list[Path], int, dict]:
    """Transcribe a panel and credit it answer by answer. Returns (finished, new batches, cards, summary).

    Text alone names the speaker (panel_answers). Not finished means the budget ran out: the
    transcript, the proposals and every answer already cut stay in WORK_DIR, so the next pass
    picks up where this one stopped and pays for none of it again.
    """
    url = clip.get("url") or f"https://www.youtube.com/watch?v={clip['id']}"
    transcript = WORK_DIR / f"n-clip-{clip['id']}.json"
    # A transcription the deadline cuts off is paid for and thrown away, so one is only started
    # with time to finish it: about a minute per eight minutes of audio (an hour took 5 min).
    need = PANEL_MIN_SECONDS if transcript.is_file() else max(
        PANEL_MIN_SECONDS, int(clip.get("seconds") or 0) // 8 + 240)
    if int(deadline - time.monotonic()) < need:
        return False, [], 0, {}
    stage_inbox_audio(clip["id"], url)
    env = os.environ.copy()
    curated_title = curated_topic_title(clip["title"])
    if not transcript.is_file():
        cmd = [sys.executable, str(WORKER / "pipeline.py"), url,
               "--streamer", clip["channel"], "--title", curated_title,
               "--save-transcript", str(transcript)]
        try:
            proc = subprocess.run(cmd, cwd=str(REPO), capture_output=True, text=True,
                                  env=env, check=False,
                                  timeout=max(60, int(deadline - time.monotonic()) - 60))
        except subprocess.TimeoutExpired:
            log("    transcribe timed out")
            transcript.unlink(missing_ok=True)
            return False, [], 0, {}
        if proc.returncode != 0 or not transcript.is_file():
            tail = [l for l in (proc.stdout + proc.stderr).splitlines()
                    if any(w in l.lower() for w in ("error", "failed", "exceed"))]
            log(f"    transcribe failed: {' | '.join(tail[-2:]) or 'unknown'}")
            return False, [], 0, {}
    # English only, as for a clip: a panel in another language makes no card (LOUD's pressers).
    foreign = not_english(transcript_text(transcript))
    if foreign:
        log(f"    not English, no cards: {foreign[:120]}")
        return True, [], 0, {"proposed": 0, "answers": 0, "speakers": [], "earlierBatches": 0,
                             "notEnglish": foreign[:200]}
    import panel_answers
    import logging
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s", datefmt="%H:%M:%S")
    result = panel_answers.run(
        url, transcript, clip["title"], clip["channel"], description,
        clip.get("uploadDate") or "", WORK_DIR, env, team=team,
        second_pass=os.environ.get("VQD_CLIP_SECOND_PASS") == "1",
        proposals_path=WORK_DIR / f"p-clip-{clip['id']}.json", deadline=deadline - 30,
        stream=mode in ("compilation", "conversation"), named=mode != "compilation")
    speakers = sorted({s["who"] for s in result["verified"]})
    summary = {"proposed": result["proposed"], "answers": len(result["verified"]),
               "speakers": speakers, "earlierBatches": len(result["earlier"])}
    if mode:
        summary["mode"] = mode
        summary["stream"] = result.get("stream") or {}
    return (bool(result["complete"]), [Path(b) for b in result["batches"]],
            int(result["cards"]), summary)


def merge_second_pass(first: list[dict], second: list[dict]) -> list[dict]:
    """First-pass quotes, plus second-pass quotes that share no audio with them."""
    kept = list(first)
    spans = [(float(q.get("startSeconds") or 0), float(q.get("endSeconds") or 0)) for q in kept]
    for quote in second:
        start = float(quote.get("startSeconds") or 0)
        end = float(quote.get("endSeconds") or 0)
        if all(end <= a or start >= b for a, b in spans):
            quote["secondPass"] = True
            kept.append(quote)
            spans.append((start, end))
    return kept


def second_pass(first: list[dict], url: str, login: str, title: str,
                transcript: Path, env: dict, timeout: int) -> list[dict]:
    """Read the clip again, answer by answer. The first pass is never at risk.

    On 22 clips this took 58 cards to 70. The same words are never carded twice,
    and if this pass fails for any reason the first pass ships as it was.
    """
    out = transcript.with_name(transcript.name.replace("n-clip-", "x-clip-", 1))
    try:
        proc = subprocess.run(
            [sys.executable, str(WORKER / "pipeline.py"), url, "--streamer", login,
             "--title", title, "--dry-run", "--from-transcript", str(transcript),
             "--output", str(out)],
            cwd=str(REPO), capture_output=True, text=True, check=False, timeout=timeout,
            env={**env, "VQD_CLIP_GATES": "dense"})
        if proc.returncode != 0:
            log("    second pass failed; keeping the first")
            return first
        second = json.loads(out.read_text()).get("quotes", [])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log(f"    second pass failed ({exc}); keeping the first")
        return first
    finally:
        out.unlink(missing_ok=True)
    merged = merge_second_pass(first, second)
    log(f"    second pass: {len(first)} -> {len(merged)} cards")
    return merged


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--channels", nargs="*", default=CHANNELS + video_sources.x_folders())
    ap.add_argument("--per-channel", type=int, default=10)
    ap.add_argument("--budget-minutes", type=float, default=20)
    ap.add_argument("--dry-run", action="store_true",
                    help="list what would be processed and stop")
    args = ap.parse_args()

    deadline = time.monotonic() + args.budget_minutes * 60
    seen = load_seen()
    produced: list[Path] = []
    panels: list[dict] = []
    panel_queue: list[dict] = []
    total_cards = 0

    # PHASE 1 — survey every channel and resolve who is speaking. Cheap: one
    # metadata call per clip, no download, no transcription.
    candidates: list[dict] = []
    for channel in args.channels:
        log(f"@{channel}")
        try:
            clips = recent_clips(channel, args.per_channel)
        except Exception as exc:  # noqa: BLE001
            log(f"  lookup failed: {exc}")
            continue

        for clip in clips:
            if already_seen(clip, seen):
                continue
            if not (min_seconds(clip) <= clip["seconds"] <= MAX_CLIP_SECONDS):
                seen[clip["id"]] = {
                    "skipped": "duration", "seconds": clip["seconds"],
                    "policyVersion": CLIP_POLICY_VERSION,
                }
                continue
            if is_x(clip):
                entry = x_candidate(clip, seen)
                if entry:
                    candidates.append(entry)
                continue

            # WHO IS TALKING, by the strongest signal the clip carries.
            #
            # This used to be ninety lines of branches that asked the credits
            # line first, the title second, and the watched Twitch roster for
            # permission. Measured on the 359 clips in the state bucket, it
            # refused 208 of them — 38 of 51 hours — and almost all of the
            # loss was the two channels that publish sit-down interviews and
            # press conferences. clip_subject carries the full post-mortem.
            #
            # Two things changed. A credit is only read where the description
            # presents one, so a journalist's own second channel is no longer
            # mistaken for the speaker. And the bar is identity rather than
            # bandwidth: the watched roster still ORDERS the queue below, via
            # candidate_priority, but it no longer decides who may be quoted.
            # A metadata read that FAILS is not a clip that was judged. The
            # old path deferred on a timed-out description lookup rather than
            # marking it seen, and that invariant has to survive: a transient
            # failure must not bury a clip for ever.
            try:
                meta = inbox_meta(clip["id"])
            except Exception as exc:                     # noqa: BLE001
                detail = " ".join(str(exc).split())[:120]
                log(f"  defer (metadata unreadable: {detail}) "
                    f"{clip['title'][:44]}")
                continue
            subject = clip_subject.resolve(
                channel, clip["title"], meta.get("description") or "")
            if channel in video_sources.panels():
                # A team podcast: several people on every upload, so a title naming one of them
                # ("Zellsis Talks About...") is the topic, not the only voice. Held like a presser.
                subject = clip_subject.Subject(
                    basis="panel-source", team=channel, is_panel=True,
                    evidence=" ".join((clip["title"] or "").split())[:140])

            if subject.is_panel and PANEL_ATTRIBUTION:
                # Several people answer in turn. Each answer is credited only where the text
                # names who is answering (panel_answers); the rest makes no card.
                panel_queue.append({
                    "clip": clip,
                    # A team panel's room is that team. A panel source's (Sentinels) is its team
                    # plus whoever the title names, so guests can be credited.
                    "team": subject.team if subject.basis == "press-conference" else "",
                    "description": meta.get("description") or "",
                })
                continue

            if subject.is_panel:
                # A press conference is several players answering in turn, and
                # the title names the team, never one person. Attributing the
                # whole transcript to anybody would be the worst mistake this
                # desk can make, so it is parked HERE rather than guessed —
                # and parked loudly, with the hours it is holding, because a
                # silent drop is what hid this for months. Per-answer
                # attribution is the next build; see clip_subject.
                reason = (f"press conference ({subject.team or 'team'}) — "
                          f"several speakers, held for per-answer attribution")
                if subject.basis == "panel-source":
                    reason = (f"{channel} is a panel source — several speakers on every "
                              f"upload, held for per-answer attribution")
                log(f"  park ({reason}) {clip['title'][:40]}")
                panels.append(clip)
                seen[clip["id"]] = {
                    "skipped": reason, "policyVersion": CLIP_POLICY_VERSION}
                continue

            mode = "" if subject.handle else multi_mode(subject.refusal, clip["title"])
            if mode:
                # Several voices and no one name for them: each stretch is credited only where the
                # text proves who said it (panel_answers with the stream match), the rest makes no card.
                panel_queue.append({"clip": clip, "team": "", "mode": mode,
                                    "description": meta.get("description") or ""})
                continue

            if not subject.handle:
                log(f"  skip ({subject.refusal}) {clip['title'][:44]}")
                seen[clip["id"]] = {
                    "skipped": subject.refusal,
                    "policyVersion": CLIP_POLICY_VERSION,
                }
                continue

            # TWO DIFFERENT DOUBTS, and a first draft of this wiring
            # conflated them. `subject.verified` asks whether the NAME is a
            # real person. `source_host_unverified` asks whether we know whose
            # STREAM the audio is, which is what licenses the warning "verify
            # the voice before publishing" — a title can name a real player
            # and still not prove the voice on the tape is his.
            unknown_stream = (not subject.host
                              and subject.basis.startswith("title"))
            notes = list(subject.notes)
            if not subject.verified:
                notes.append(
                    f"{subject.handle} is not on the roster — identity rests "
                    f"on the clip channel naming him")
            candidates.append({
                "clip": clip,
                # The login where one exists, so pipeline.py can still find
                # the stream; the roster handle otherwise.
                "speaker": subject.login or subject.handle,
                "host": subject.host,
                "is_guest": bool(subject.host),
                "source_host_unverified": unknown_stream,
                "subject_basis": subject.basis,
                "subject_notes": notes,
            })

    # PHASE 2 — spend the budget in editorial-topic order.
    #
    # The channel editors have already identified the subject worth clipping.
    # Topic therefore leads the sort; priority speaker, channel order and upload
    # recency break ties. Duration is last so a long ranked fragment cannot bury
    # a short coaching, map-pool, roster or Champions take.
    candidates.sort(key=candidate_priority)
    if candidates:
        log(f"  {len(candidates)} clip(s) queued: "
            + ", ".join(c["speaker"] for c in candidates[:6]))

    x_today = x_done_today(seen)
    for entry in candidates:
        clip, speaker = entry["clip"], entry["speaker"]
        host, is_guest = entry["host"], entry["is_guest"]
        if time.monotonic() >= deadline:
            log(f"  budget spent — {len(candidates) - len(produced)} clip(s) left")
            break
        if entry.get("x") and x_today >= X_PER_DAY:
            log(f"  X cap: {X_PER_DAY} X posts transcribed today; @{clip.get('account')} waits")
            continue

        log(f"  {speaker:12} {clip['seconds']:>4}s"
            f"{' [guest on ' + host + ']' if is_guest else ''}"
            f"{' [X @' + str(clip.get('account')) + ']' if entry.get('x') else ''}  "
            f"{clip['title'][:44]}")
        if args.dry_run:
            continue

        ok, cards = process_clip(
            clip,
            speaker,
            deadline,
            host=host if is_guest else "",
            source_host_unverified=bool(entry.get("source_host_unverified")),
            # An X post's own notes (who named the speaker, a repost) go on its cards.
            **({"notes": entry.get("subject_notes")} if entry.get("x") else {}),
        )
        if not ok:
            log("    deferred for retry; clip was not marked seen")
            continue
        seen[clip["id"]] = {"login": speaker, "cards": cards,
                            "at": datetime.now(timezone.utc).isoformat(),
                            **({"platform": "x", "basis": entry.get("subject_basis")} if entry.get("x") else {})}
        if entry.get("x"):
            x_today += 1
        save_seen(seen)
        total_cards += cards
        log(f"    {cards} card(s)")
        if cards:
            produced.append(WORK_DIR / f"c-clip-{clip['id']}.json")

    # PHASE 3 — panels, with what the budget has left. Newest first.
    panel_queue.sort(key=lambda e: (e["clip"].get("uploadDate") or "",
                                    e["clip"].get("fetchedAt") or ""), reverse=True)
    if panel_queue:
        log(f"  {len(panel_queue)} panel(s) to credit answer by answer: "
            + ", ".join(e["clip"]["title"][:40] for e in panel_queue[:3]))
    for n, entry in enumerate(panel_queue):
        clip = entry["clip"]
        if n >= PANELS_PER_RUN:
            log(f"  {len(panel_queue) - n} panel(s) wait for the next pass")
            break
        if deadline - time.monotonic() < PANEL_MIN_SECONDS:
            log(f"  budget spent — {len(panel_queue) - n} panel(s) wait for the next pass")
            break
        log(f"  panel {clip['seconds']:>5}s  {clip['title'][:60]}")
        if args.dry_run:
            continue
        try:
            done, batches, cards, summary = process_panel(
                clip, entry["team"], entry["description"], deadline, mode=entry.get("mode", ""))
        except Exception as exc:  # noqa: BLE001 - one panel must not lose this pass's other cards
            log(f"    panel failed: {' '.join(str(exc).split())[:160]}; it waits for the next pass")
            continue
        produced.extend(batches)
        total_cards += cards
        log(f"    {cards} card(s) from {len(batches)} answer(s)")
        if not done:
            log("    not finished; the answers cut so far are kept and the rest wait")
            continue
        seen[clip["id"]] = {"login": "multi" if entry.get("mode") else "panel",
                            "speakers": summary.get("speakers", []),
                            "cards": cards, "panel": summary,
                            "at": datetime.now(timezone.utc).isoformat(),
                            "policyVersion": CLIP_POLICY_VERSION}
        save_seen(seen)

    if not args.dry_run:
        save_seen(seen)
    if panels:
        hours = sum(int(c.get("seconds") or 0) for c in panels) / 3600
        log(f"{len(panels)} press conference(s) parked, {hours:.1f} hours — "
            f"they need per-answer attribution, not a single byline")
    log(f"{total_cards} card(s) from {len(produced)} batch(es)")
    for path in produced:
        print(path)
    return 0 if produced else 1


if __name__ == "__main__":
    sys.exit(main())
