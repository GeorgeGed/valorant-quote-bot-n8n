"""Transcription with word-level timestamps.

Word timestamps are a hard product requirement: without them a quote cannot be
verified or timestamped, so a chunk that returns no word array is treated as a
failure rather than being allowed to produce a "verified" quote.

Two interchangeable backends:
  openai — hosted speech-to-text with verbose_json + word granularity.
  local  — faster-whisper on this machine (word_timestamps=True), no API cost.
"""

from __future__ import annotations

import logging
import os
import re
import time
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from matching import Word, normalize_token
from budget import default_ledger

log = logging.getLogger("vqd.transcribe")

# The vocabulary prompt the decoder is primed with. Whisper spells a name the
# way the prompt spells it, so anything missing here comes back as whatever
# ordinary English it sounded like: "keiko" became "Kiko" and "NRG" became
# "energy" on the 22 Oct sliggytv VOD, and the card quoted him saying words he
# had not said. The list used to be a hand-written snapshot of the 2026 scene,
# so every player signed since then was unspellable by construction.
#
# It is built from the roster instead, newest signing included, and capped
# because the decoder only reads ~224 tokens of prompt — past that the tail is
# silently dropped, which is worse than choosing what goes in.

# The SIXTH hand-written copy of the agent and map lists, and the only one that
# can prevent a mangling rather than report it: a word the decoder has never
# been shown is a word it will spell as something else. It held 11 of the 28
# agents, 8 of the 12 maps and none of the 18 guns, and the three names it was
# missing are the three George's deck of 4 November 2026 got wrong — KAY/O came
# out "Kayle" on cards 15 and 48, Gekko "Gecko", Corrode "Corotta".
#
# Deliberately NOT completed from agents.py, measured: the whole prompt is
# capped at _VOCAB_CHARS and 48 team names plus the streamer list already leave
# room for only 20 of the 320 roster handles _roster_vocab_terms offers. A full
# 28 agents + 12 maps takes that to 2, and agents alone to 4 — the cure would
# cost more mangled PLAYER names than it saves agents. These three cost 23
# characters and take the player handles from 20 to 18, dropping Demon1 and
# al0rante.
#
# The budget is the real defect and it is George's call, not this file's: 300 of
# the 320 handles never reach the decoder, Karon, lukxo and Sacy among them,
# which is why cards 8, 43 and 67 of that deck mis-spelt a person.
# Measured 9 November: this list cost 110 of the 223 tokens — half the prompt —
# to spell words a speech model already knows, while 309 of 321 player handles
# never reached the decoder at all. Only three of these were ever observed
# coming back wrong (KAY/O as "Kayle", Gekko as "Gecko", Corrode as "Corotta"),
# and an agent name is a closed list of 28 that the editorial layer can repair
# afterwards. A player handle is not, and respelling one automatically has
# failed four separate measured times in this repo.
_VOCAB_TAIL = "Valorant, VCT, KAY/O, Gekko, Corrode"

# Said aloud on their own streams every broadcast, and most carry no current
# team, so the roster pass below would never reach them.
_VOCAB_STREAMERS = (
    "FNS, TenZ, tarik, s0m, Sliggy, Subroza, ardiis, Marved, Zellsis, johnqt, "
    "Shanks, Sideshow, TMV, Mini, aceu, Boaster"
)

# The decoder reads the LAST 223 tokens of the prompt — Whisper keeps
# prompt_tokens[-(n_ctx // 2 - 1):], n_ctx being 448. Anything before that is
# dropped, and dropped silently.
#
# THE PROMPT HAS BEEN OVER THE LIMIT SINCE IT WAS WRITTEN, and the arithmetic
# that hid it was "four characters per token". Handles and team tags are not
# English: measured with Whisper's own tokenizer, this vocabulary runs at 2.24
# characters per token, so the 891-character string the file believed was 222
# tokens is 397 — 174 over.
#
# The 174 that fell off were the head, which is to say every name the desk
# actually cares about:
#
#   FNS, TenZ, tarik, s0m, Sliggy, Subroza, ardiis, Marved, Zellsis, johnqt,
#   Shanks, Sideshow, TMV, Mini, aceu, Boaster, Sentinels, NRG, 100 Thieves,
#   Cloud9, EG, LOUD, MIBR, FURIA, ... G2 Esports, FNATIC, Team Liquid,
#   Paper Rex, KIWOOM DRX, T1, Gen.G, Team Secret, RRQ, FULL SENSE, ZETA
#
# What survived, and was therefore the entire benefit the desk was getting:
# GE, NS, DFM, VARREL, EDG, BLG, FPX, TE, WOL, TEC, DRG, JDG, XLG, TYLOO, KBG.
# Chinese and Japanese team tags, while "NRG" went out as "energy" on the
# 22 October sliggytv VOD and the comment above blamed the budget.
_VOCAB_TOKEN_BUDGET = 223
# Land short of the cliff, not on it: a count that is a few tokens optimistic
# costs the first names in the list, which are the ones that matter most.
_VOCAB_MARGIN = 8


def _token_count(text: str) -> int:
    """Tokens as Whisper counts them, over-estimated when it cannot be sure.

    Neither tokenizer is in worker/requirements.txt, so production may have
    no way to count exactly. The fallback divides by 2.0 against a measured
    2.24, which over-counts by about a tenth — and over-counting only trims
    the list, while under-counting silently throws the head away, which is
    the bug this function exists to end.
    """
    try:
        # Whisper's own multilingual tokenizer, which is the only exact
        # answer. tiktoken's gpt2 encoding is close but not the same and
        # under-counts this vocabulary by about 3%, which is enough to push
        # the first few names back off the front.
        from mlx_whisper.tokenizer import get_tokenizer

        return len(get_tokenizer(multilingual=True, language="en",
                                 task="transcribe").encode(text))
    except Exception:
        pass
    try:
        import tiktoken

        return int(len(tiktoken.get_encoding("gpt2").encode(text)) * 1.06)
    except Exception:
        pass
    return int(len(text) / 2.0) + 1


def _roster_vocab_terms() -> tuple[list[str], list[str]]:
    """(team names, player handles) worth spelling for the decoder.

    Word-handles are left out on purpose: priming the decoder with "nothing"
    or "after" buys nothing, because it already spells those correctly.
    """
    import json

    root = Path(__file__).resolve().parent.parent
    roster = root / "config" / "editorial" / "roster.json"
    data = json.loads(roster.read_text())

    try:
        from editorial import _handles_that_are_words

        words = _handles_that_are_words()
    except Exception:  # pragma: no cover - the filter is an optimisation
        words = frozenset()

    teams = []
    for key, team in (data.get("teams") or {}).items():
        name = (team.get("name") or key).strip()
        # "Wuxi Titan Esports Club" is never what anyone says out loud, and it
        # costs four times what "TEC" costs in a prompt this small.
        teams.append(name if len(name) <= 11 else key)

    # stars.json ranks each team's players by how recognisable they are, which
    # is the closest thing the repo has to "likely to be said out loud".
    stars_path = root / "config" / "editorial" / "stars.json"
    try:
        ranked = json.loads(stars_path.read_text()).get("stars") or {}
    except Exception:
        ranked = {}

    players, seen = [], set()
    for rank in range(5):
        for team_players in ranked.values():
            if rank >= len(team_players):
                continue
            handle = str(team_players[rank]).strip()
            key = handle.lower()
            if len(handle) < 3 or key in seen or key in words:
                continue
            seen.add(key)
            players.append(handle)

    for person in data.get("players") or []:
        handle = (person.get("handle") or "").strip()
        key = handle.lower()
        if len(handle) < 3 or not person.get("team") or key in seen or key in words:
            continue
        seen.add(key)
        players.append(handle)

    return teams, players


def _fit(parts: list[str], budget: int) -> list[str]:
    """As many of `parts`, in order, as fit in `budget` tokens joined by ", "."""
    kept: list[str] = []
    for part in parts:
        candidate = ", ".join(kept + [part])
        if _token_count(candidate) > budget:
            break
        kept.append(part)
    return kept


@lru_cache(maxsize=1)
def _roster_index() -> tuple[dict[str, str], dict[str, list[str]], dict[str, str]]:
    """(handle/alias -> handle, team code -> handles, team word -> code).

    The third map exists because a title says "Fnatic" and the roster keys the
    team "FNC". Without it the one clip whose title names the team — which is
    most of them on an interview channel — matched nothing.
    """
    import json
    root = Path(__file__).resolve().parent.parent
    try:
        data = json.loads(
            (root / "config" / "editorial" / "roster.json").read_text())
    except (OSError, ValueError):
        return {}, {}, {}
    by_name: dict[str, str] = {}
    by_team: dict[str, list[str]] = {}
    team_words: dict[str, str] = {}
    for code, team in (data.get("teams") or {}).items():
        team_words[code.lower()] = code
        name = ((team or {}).get("name") or "").strip()
        if len(name) >= 3:
            team_words[name.lower()] = code
            # "Team Vitality" is said as "Vitality", "Paper Rex" as "PRX" or
            # in full; the distinctive word is enough to pin the roster.
            for word in _WORDISH.findall(name):
                if len(word) >= 4 and word.lower() not in {"team", "esports",
                                                           "gaming", "club"}:
                    team_words.setdefault(word.lower(), code)
        for alias in (team or {}).get("aliases") or []:
            if isinstance(alias, str) and len(alias) >= 3:
                team_words.setdefault(alias.lower(), code)
    for person in data.get("players") or []:
        handle = (person.get("handle") or "").strip()
        if len(handle) < 2:
            continue
        by_name[handle.lower()] = handle
        for alias in person.get("aliases") or []:
            if isinstance(alias, str) and len(alias) >= 2:
                by_name.setdefault(alias.lower(), handle)
        team = (person.get("team") or "").strip()
        if team:
            by_team.setdefault(team, []).append(handle)
    return by_name, by_team, team_words


_WORDISH = re.compile(r"[^\W_]+", re.UNICODE)

# How many days of the desk's own output to mine for names. Three is where the
# measurement levelled off: one day covered 3 of the 19 handles the 9 November
# deck mis-spelt, two covered 5, three covered 8, and the set was still only 47
# names — 141 tokens, which fits the prompt.
_RECENT_DAYS = int(os.environ.get("VQD_VOCAB_RECENT_DAYS", "3"))


@lru_cache(maxsize=1)
def recent_subjects() -> list[str]:
    """Players the desk has been talking about lately, most recent first.

    The best predictor of the names in tonight's audio is the names in last
    night's cards. A roster move is discussed for days: on 9 November the desk
    mis-spelt Chronicle, TenZ, aspas, zekken, johnqt, neT, OXY and FNS, and all
    eight had been named in its OWN cards over the previous three days.

    This is not circular — these batches are written before tonight's recording
    exists — and it is free, because the files are already mirrored into the
    container by nightly.STATE_FILES.
    """
    import json
    home = Path(os.environ.get("HOME", str(Path.home())))
    folder = home / "vqd-data" / "batches"
    try:
        files = sorted(folder.glob("*-full.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
    by_name, _, _ = _roster_index()
    # "signed", "basic", "nobody" and "something" are all real handles AND
    # ordinary English, so mining prose for them primes the decoder to hear a
    # player every time a sentence uses the word. _handles_that_are_words is
    # the gate the rest of the desk already uses for exactly this.
    try:
        from editorial import _handles_that_are_words
        words = _handles_that_are_words()
    except Exception:  # pragma: no cover - the filter is an optimisation
        words = frozenset()
    out: list[str] = []
    seen: set[str] = set(words)
    for path in files[:_RECENT_DAYS]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        quotes = data.get("quotes") if isinstance(data, dict) else data
        for quote in quotes or []:
            if not isinstance(quote, dict):
                continue
            blob = " ".join(str(quote.get(k) or "") for k in
                            ("leadIn", "tweetDraft", "aboutTeam", "streamTitle"))
            for token in _WORDISH.findall(blob):
                handle = by_name.get(token.lower())
                if handle and handle.lower() not in seen:
                    seen.add(handle.lower())
                    out.append(handle)
    return out


def vocab_for(streamer: str = "", title: str = "") -> list[str]:
    """The players most likely to be SAID in this particular recording.

    223 tokens is the whole prompt Whisper reads, and the roster offers 321
    handles — so no global list can ever be the right list. Measured on the
    9 November deck: of the 19 handles the desk mis-spelt badly enough to need
    a Liquipedia check, the shipped prompt carried 2, and spending every
    available token on players instead of agent names carried 4. The ceiling is
    not the allocation, it is the idea of a fixed list.

    What is actually knowable before transcribing: who is talking, who they
    play with, and — for a clip — who the title says the piece is about. That
    is a few dozen names, and they are the few dozen the recording will use.

    Order is the budget, because _fit takes a prefix: the speaker first, then
    anyone the title names, then the speaker's current teammates, then the
    global ranking as filler.
    """
    by_name, by_team, team_words = _roster_index()
    out: list[str] = []
    seen: set[str] = set()

    def add(handle: str) -> None:
        key = handle.lower()
        if key not in seen:
            seen.add(key)
            out.append(handle)

    login = (streamer or "").strip().lower()
    me = by_name.get(login)
    if not me and login:
        # A Twitch login is not always the handle (timotino07 is Timotino,
        # smthlikeyou11 is PRX's something). Without the alias, an aliased
        # streamer's prompt carried neither them nor their teammates (7 Dec 2026).
        try:
            from image_roster import HANDLE_ALIASES
        except ImportError:
            HANDLE_ALIASES = {}
        me = by_name.get(HANDLE_ALIASES.get(login, "").lower())
    if me:
        add(me)

    # The title of a clip names its subject almost by definition: "Boaster
    # Opens Up About His Fnatic Career" is the whole reason that card said
    # "Kron" instead of Chronicle — the one name the decoder most needed was
    # sitting in the filename.
    for token in _WORDISH.findall(title or ""):
        hit = by_name.get(token.lower())
        if hit:
            add(hit)

    # The speaker's own team, and any team the title names by code, by full
    # name or by its distinctive word.
    wanted: list[str] = []
    for team, handles in by_team.items():
        if me and me in handles:
            wanted.append(team)
    for token in _WORDISH.findall(title or ""):
        code = team_words.get(token.lower())
        if code and code not in wanted:
            wanted.append(code)
    for team in wanted:
        for mate in by_team.get(team, []):
            add(mate)

    return out


def _build_vocab() -> str:
    """A prompt that FITS, so that all of it is read.

    Team names are not here any more. They cost 169 of the 223 tokens for 48
    of them, and a mangled team is the one kind of name this desk can already
    repair after the fact — fix_team_casing and team_spelling_conflicts both
    run on every card, and "team casing: Loud -> LOUD" is a routine note. A
    mangled PLAYER handle cannot be repaired: automatic respelling has failed
    four separate measured times here, most recently when "Lucho" matched
    "lucio" and "Valeran" matched "valen", both different real players.

    So the budget goes to what nothing downstream can fix. The jargon is gone
    for the same reason the word-handles were never included: the decoder
    spells "pistol" and "retake" correctly without being told.
    """
    return build_vocab()


# A prompt that is a bare comma list makes whisper-1 stop punctuating: a 33-minute FNS reaction
# (13 Nov) came back as one unbroken stream, and the run-on gate then threw away 8 of its 30
# proposals as "no sentence break". The politics lane measured the same thing (a prompt ending
# in "." took a Sunday show from 0 to 5 cards). One token; set VQD_VOCAB_END="" to compare.
_VOCAB_END = os.environ.get("VQD_VOCAB_END", ".")


def build_vocab(streamer: str = "", title: str = "") -> str:
    """The prompt for ONE recording, not for the game.

    The names that matter are put first and the global ranking fills whatever
    is left, so the budget is spent on the people this recording is about
    rather than on the twenty most famous players in VALORANT.

    `_VOCAB_TAIL` keeps only the three terms measured as actually mangled —
    KAY/O came back "Kayle", Gekko "Gecko", Corrode "Corotta". The other
    thirty-four agent and map names cost 110 of the 223 tokens, which is half
    the prompt spent telling a speech model how to spell "Haven", while 309 of
    321 player handles never reached it at all. An agent name is also a closed
    list of 28 that the editorial layer can repair after the fact; a player
    handle is not, and this module's own history records automatic respelling
    failing four separate times.
    """
    try:
        _, ranked = _roster_vocab_terms()
    except Exception as exc:  # a broken roster must not stop transcription
        log.warning("vocab: falling back to the static list (%s)", exc)
        return ", ".join(_fit([_VOCAB_STREAMERS, _VOCAB_TAIL],
                               _VOCAB_TOKEN_BUDGET - _VOCAB_MARGIN)) + _VOCAB_END

    # Order IS the budget, because _fit takes a prefix. Nearest signal first:
    # who is speaking, who the title names, who the desk has been discussing,
    # then the global ranking as filler.
    here = vocab_for(streamer, title)
    seen = {h.lower() for h in here}
    recent = [h for h in recent_subjects() if h.lower() not in seen]
    seen |= {h.lower() for h in recent}
    players = here + recent + [h for h in ranked if h.lower() not in seen]

    # The streamer block is already in the prompt; repeating a name there buys
    # nothing and costs a token each time.
    already = {w.strip().lower() for w in _VOCAB_STREAMERS.split(",")}
    players = [h for h in players if h.lower() not in already]

    fixed = f"{_VOCAB_STREAMERS}, {_VOCAB_TAIL}"
    room = _VOCAB_TOKEN_BUDGET - _VOCAB_MARGIN - _token_count(fixed) - 2
    kept = _fit(players, max(0, room))
    vocab = ", ".join([_VOCAB_STREAMERS] + kept + [_VOCAB_TAIL]) + _VOCAB_END
    ctx = {h.lower() for h in here}
    rec = {h.lower() for h in recent}
    log.info("vocab: %d of %d players (%d this recording, %d recent subjects), "
             "%d tokens of %d",
             len(kept), len(players),
             sum(1 for h in kept if h.lower() in ctx),
             sum(1 for h in kept if h.lower() in rec),
             _token_count(vocab), _VOCAB_TOKEN_BUDGET)
    return vocab


VALORANT_VOCAB = _build_vocab()



class TranscriptionError(RuntimeError):
    """A chunk could not be transcribed with usable word timestamps."""


def _words_from_openai(payload, offset: float) -> list[Word]:
    """Extract absolute-time word tokens from a verbose_json response.

    whisper-1 strips punctuation from the word array but keeps it in `segments`.
    Punctuation drives the card's paragraph beats, so it is restored here by
    aligning each word against its segment text — the wording is untouched.
    """
    raw_words = getattr(payload, "words", None)
    if raw_words is None and isinstance(payload, dict):
        raw_words = payload.get("words")
    if not raw_words:
        return []

    words: list[Word] = []
    for item in raw_words:
        text = getattr(item, "word", None) if not isinstance(item, dict) else item.get("word")
        if text is None:
            text = getattr(item, "text", None) if not isinstance(item, dict) else item.get("text")
        start = getattr(item, "start", None) if not isinstance(item, dict) else item.get("start")
        end = getattr(item, "end", None) if not isinstance(item, dict) else item.get("end")
        if text is None or start is None or end is None:
            continue
        words.append(
            Word(text=str(text).strip(), start=float(start) + offset, end=float(end) + offset)
        )

    segments = getattr(payload, "segments", None)
    if segments is None and isinstance(payload, dict):
        segments = payload.get("segments")
    if segments:
        words = _restore_punctuation(words, segments)
    return words


# Sentence punctuation a segment token may donate back to a word. Brackets and
# quote marks are the segment text's own layout, not something the speaker said,
# so they are never copied onto a word.
_TAIL_PUNCT = re.compile(r"[.,!?;:]+$")

# "..." is reserved: matching.find_quote uses it to mark a stretch the card left
# out, so a run of dots donated from the segment text would read to a viewer as
# an edit that never happened. A run collapses to one full stop.
_DOT_RUN = re.compile(r"\.{2,}")

# One segment token can cover several word tokens. whisper-1 wrote Zellsis
# spelling his name out as the single token "p-o-p-m-o-n-z?" against seven word
# tokens, so the grouping window has to be wider than a hyphenated pair.
_MAX_GROUP = 8

# A token's own letters, with the punctuation around it taken off, so "money,"
# and "(yeah)" can be compared with a word letter for letter.
_SPELLING_EDGE = re.compile(r"^[^\w']+|[^\w']+$")


def _segment_field(segment, name):
    """Read a field from a segment that may be an SDK object or a plain dict."""
    if isinstance(segment, dict):
        return segment.get(name)
    return getattr(segment, name, None)


def _segment_tokens(segments) -> list[tuple[str, str, str]]:
    """Flatten the segment text into (comparison form, trailing punctuation, spelling).

    The comparison form is matching.normalize_token, the same normalisation the
    quote matcher uses, so a word can only ever be paired with a segment token
    that reduces to the identical letters.

    The spelling is the token with its surrounding punctuation stripped. It is
    carried for CASE only, and only where the letters already match: see the
    capitals note in _restore_punctuation.
    """
    items: list[tuple[str, str, str]] = []
    for segment in segments:
        text = _segment_field(segment, "text") or ""
        for token in text.split():
            found = _TAIL_PUNCT.search(token)
            tail = _DOT_RUN.sub(".", found.group(0)) if found else ""
            normalized = normalize_token(token)
            if normalized:
                items.append((normalized, tail, _SPELLING_EDGE.sub("", token)))
    return items


def _group_end(parts: list[str], start: int, stop: int, target: str) -> int | None:
    """Index of the last part whose run from `start` spells `target` exactly.

    Used in both directions: several word tokens making up one segment token,
    and several segment tokens making up one word token.
    """
    if not target:
        return None
    accumulated = ""
    for index in range(start, min(stop, start + _MAX_GROUP)):
        accumulated += parts[index]
        if accumulated == target:
            return index
        if len(accumulated) >= len(target):
            return None
    return None


def _restore_punctuation(words: list[Word], segments) -> list[Word]:
    """Re-attach punctuation and capitals from segment text onto the words.

    A word is only ever given back the trailing punctuation, and the capital,
    that the segment text already had around that same word. Nothing is added,
    removed, or respelled.

    15 October 2026. The previous version walked a single cursor and advanced it
    only on a match, so the first word the segment text did not account for
    parked the cursor for good and every later word in the chunk came out bare.
    Measured on George's 15 October deck: 55,076 of the 67,128 transcript words
    across the three VODs carried no punctuation (82%), and punctuation survived
    only a prefix of each 19.5-minute chunk before dying — 267s into JohnQT's
    chunk 6, which is exactly why card 5 ("This agent is so shit." at +203s) is
    punctuated and card 6 (+1007s) is word soup from the same chunk and speaker.
    All 13 quotes in the three batch files fit that prefix rule.

    What parked the cursor was usually a hyphenated compound: whisper-1 writes
    "off-angle." as one segment token while the word array splits it into "off"
    and "angle". The old fuzzy branch then matched on a three-character prefix,
    which both respelled "off" as "off-angle." (a word the speaker never said,
    and the module promised never to write) and left "angle" parked with nothing
    to match it. That rewrite put 25 invented tokens into this deck's three
    transcripts, among them "one-way way", "re-smoke smoke", "Yep-ers. ers",
    "anti-cheat cheaters" and "1-4. 4".

    Alignment now runs through difflib, which resyncs after a divergence instead
    of jamming on it, and the grouping cases are matched exactly rather than by
    prefix, so a compound donates its full stop to the LAST word of the group
    where a reader expects it and no word is respelled.
    """
    seg_items = _segment_tokens(segments)
    if not seg_items:
        return list(words)

    word_norms = [normalize_token(w.text) for w in words]
    restored = list(words)

    def attach(index: int, item: tuple[str, str, str]) -> None:
        """Give one word back the mark and the capital the segment text had."""
        if not word_norms[index]:
            return
        _, tail, spelling = item
        current = restored[index]
        text = current.text.strip()
        if not text:
            return
        # Capitals, where the letters are already identical. Whisper hands this
        # worker a word array with neither punctuation nor capitals and writes
        # both only into the segment text: in JohnQT's chunk 0 of 13 October the
        # old cursor died at t=46s, and every one of the ~1,180 stored words
        # after it, to the end of that chunk, is bare lowercase, including 57
        # standalone "i". The 840 capitalised "I" in that same file are all ones
        # the old code copied over from the segment text.
        #
        # 15 October 2026. The rewrite above stopped copying the segment token,
        # which killed the respelling and the capitals together. Rebuilding all
        # 13 quotes of George's deck through it: every one came out entirely
        # lowercase ("i genuinely think i have the hardest valorant games of all
        # time", "sky is just the most broken"), which is 13 unpostable cards,
        # and two rails downstream read capitals as evidence —
        # editorial.unknown_capitalised_names, which caught the three invented
        # names on this deck (NoCom, Quintree, Thunderpik), and
        # substance.speech_clauses, which breaks a clause on a mid-line capital.
        #
        # Case is presentation, not wording: audit.py compares lower-cased
        # words, so this cannot move a quote away from its transcript. It is
        # still kept strictly ADDITIVE — the segment's spelling is taken only
        # when it is the same letters in the same order and it CAPITALISES
        # something the word left lower case, so no word is ever respelled and
        # no capital the word already had is taken away.
        if (spelling and spelling.lower() == text.lower()
                and spelling != text and spelling.lower() != spelling):
            text = spelling
        # Leave a word that already ends in punctuation alone. Only the tail is
        # ever touched: a LEADING dot is load-bearing, because audit.py keeps
        # ".6" and "6" apart on purpose.
        if tail and text[-1] not in ".,!?;:":
            text = text + tail
        if text != current.text.strip():
            restored[index] = Word(text, current.start, current.end)

    seg_norms = [item[0] for item in seg_items]
    opcodes = SequenceMatcher(None, word_norms, seg_norms, autojunk=False).get_opcodes()
    for tag, word_lo, word_hi, seg_lo, seg_hi in opcodes:
        if tag == "equal":
            for offset in range(word_hi - word_lo):
                attach(word_lo + offset, seg_items[seg_lo + offset])
        elif tag == "replace":
            # The two streams disagree here. That is usually about grouping
            # rather than wording, so try both groupings before giving up; a
            # real disagreement costs only this stretch, not the whole chunk.
            word_at, seg_at = word_lo, seg_lo
            while word_at < word_hi and seg_at < seg_hi:
                end = _group_end(word_norms, word_at, word_hi, seg_norms[seg_at])
                if end is not None:
                    attach(end, seg_items[seg_at])
                    word_at, seg_at = end + 1, seg_at + 1
                    continue
                end = _group_end(seg_norms, seg_at, seg_hi, word_norms[word_at])
                if end is not None:
                    attach(word_at, seg_items[end])
                    word_at, seg_at = word_at + 1, end + 1
                    continue
                # Genuinely different wording. Step both and let the next pair
                # resync rather than parking on this one.
                word_at += 1
                seg_at += 1
        # "delete" (a word the segment text never had) and "insert" (a segment
        # token with no word) have nothing to attach. Skipping them IS the
        # resync the old cursor could not do.
    return restored


def transcription_cost_usd(duration_seconds: float) -> float:
    """Provider-billed audio minutes, included in the shared daily cap."""
    rate = float(os.environ.get("TRANSCRIBE_USD_PER_MINUTE", "0.006"))
    return round(max(0.0, duration_seconds) / 60 * rate, 6)


def record_hosted_transcription_cost(
    model: str,
    words: list[Word],
    billed_duration_seconds: float | None = None,
) -> None:
    if billed_duration_seconds is None:
        if not words:
            return
        billed_duration_seconds = max(w.end for w in words) - min(
            w.start for w in words)
    default_ledger().record_cost(
        model, transcription_cost_usd(billed_duration_seconds),
        kind="transcription")


def transcribe_chunk_openai(
    path: Path,
    offset_seconds: float,
    api_key: str,
    model: str,
    max_retries: int = 3,
    billed_duration_seconds: float | None = None,
    vocab: str = "") -> tuple[str, list[Word]]:
    """Transcribe one chunk via OpenAI, returning (text, absolute words).

    Word timestamps are a hard product requirement, and only models supporting
    `verbose_json` can return them. As of writing that is `whisper-1`:
    `gpt-4o-transcribe` rejects verbose_json outright, so it cannot be used here
    however good its raw text is.
    """
    from openai import OpenAI  # imported lazily so local mode needs no SDK

    client = OpenAI(api_key=api_key)
    # Check before every hosted chunk, including its known provider-billed
    # duration. This prevents the last call from crossing the daily cap.
    default_ledger().check(
        additional_cost_usd=transcription_cost_usd(
            billed_duration_seconds or 0.0))
    last_error = "unknown"

    for attempt in range(max_retries):
        try:
            with path.open("rb") as fh:
                result = client.audio.transcriptions.create(
                    model=model,
                    file=fh,
                    response_format="verbose_json",
                    timestamp_granularities=["word", "segment"],
                    prompt=vocab or VALORANT_VOCAB,
                )
            words = _words_from_openai(result, offset_seconds)
            text = getattr(result, "text", "") or ""
            record_hosted_transcription_cost(
                model, words, billed_duration_seconds=billed_duration_seconds)
            if not words:
                raise TranscriptionError(
                    f"model {model} returned no word timestamps; "
                    "a word-timestamp-capable model is required"
                )
            return text, words
        except TranscriptionError:
            raise
        except Exception as exc:  # transient API/network failure
            last_error = type(exc).__name__
            detail = str(exc)
            # A 400 will never succeed on retry — surface it immediately with
            # the provider's own explanation rather than burning the retries.
            if "400" in detail or "invalid_request" in detail:
                raise TranscriptionError(
                    f"{model} rejected the request: {detail[:300]}"
                ) from None
            log.warning("transcription attempt %d failed (%s)", attempt + 1, last_error)
            time.sleep(2**attempt)

    raise TranscriptionError(f"chunk transcription failed after retries ({last_error})")


_LOCAL_MODEL_CACHE: dict[str, object] = {}


MLX_MODELS = {
    "distil-large-v3": "mlx-community/distil-whisper-large-v3",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "medium": "mlx-community/whisper-medium-mlx",
    "small": "mlx-community/whisper-small-mlx",
}

# distil-large-v3 is ENGLISH-ONLY. It does not fail on other languages, which
# is the dangerous part — it half-translates and then degenerates. Two minutes
# of Sacy's Portuguese came back as:
#
#   "in the middle, in Leviot If a Leviot Gast a lobo, nobara, because the guy
#    can't be to beoperator cord, recuado ... camp camp camp camp camp camp"
#
# That is not a transcript a quote can be matched against, and the verbatim
# matcher would reject every candidate — a silent zero-card night rather than
# a visible error.
#
# The multilingual weights handle these properly, so any non-English streamer
# is transcribed with large-v3-turbo instead. Slower than distil, but a slow
# transcript beats an unusable one.
ENGLISH_ONLY_MODELS = {"distil-large-v3"}

MULTILINGUAL_FALLBACK = "large-v3-turbo"

# Streamers who do not broadcast in English, by Twitch login.
NON_ENGLISH_STREAMERS = {
    "mixwell": "es",
    "tck10": "pt",
    "sacy": "pt",
}

# The curated YouTube clip channels. English-language channels, but their
# clips routinely carry a foreign-language trailer, a caster feed, or a
# Portuguese press conference.
#
# These are deliberately NOT pinned to a language any more. Pinning "en" was
# my first fix for the Korean problem below and it is worse than the disease:
# Whisper does not refuse audio that is not the pinned language, it TRANSLATES
# it. The LOUD half of the Champions Shanghai grand final presser came back as
# fluent English the players never said, which a verbatim desk must never
# publish. A wrong transcript announces itself; an invented one does not.
#
# What is pinned is only what is KNOWN: NON_ENGLISH_STREAMERS above, where the
# speaker's language is a fact about the person, not a guess about the audio.
# Everything else is detected and then CHECKED — see transcript_language_warning.
ENGLISH_CLIP_CHANNELS: set[str] = set()

# Scripts that are not Latin at all. Any real amount of these in a transcript
# means Whisper locked onto the wrong language.
_SCRIPTS = {
    "Korean": r"\uac00-\ud7af\u1100-\u11ff",
    "Japanese": r"\u3040-\u30ff",
    "Chinese": r"\u4e00-\u9fff",
    "Cyrillic": r"\u0400-\u04ff",
    "Arabic": r"\u0600-\u06ff",
    "Thai": r"\u0e00-\u0e7f",
}

# Function words that are common in these languages and rare-to-absent in
# English. Deliberately excludes words English shares or borrows ("no", "me",
# "a", "e", "son", "van") so an English transcript cannot trip the rail.
_ROMANCE_MARKERS = frozenset("""
    que não nao muito para como pero está estão você voce vocês obrigado
    obrigada gente então entao porque pelo pela isso aqui agora sempre
    também tambem fazer tudo nós nos eles elas uma umas uns dos das
    minha meu nossa nosso quando onde quem qual mais menos ainda já ja
    gracias porqué qué estoy estamos nosotros ustedes
""".split())


def transcript_language_warning(text: str) -> str | None:
    """A reason string when this transcript does not look like English.

    The desk matches cards against the transcript word for word, so a
    transcript in the wrong language does not produce bad cards — it produces
    NO cards, silently, because nothing can match. FNS's clip about the agent
    Hush came back as 438 words of Korean (the clip opens on Riot's Korean
    reveal trailer) with zero quotes AND zero rejections: an empty file and no
    warning anywhere.

    This does not fix the transcript. It makes the failure say its own name,
    which is the same rule the rest of run_warnings follows.
    """
    import re as _re

    body = str(text or "").strip()
    if len(body) < 40:
        return None

    letters = _re.findall(r"[^\W\d_]", body, _re.UNICODE)
    if letters:
        for name, ranges in _SCRIPTS.items():
            hits = len(_re.findall(f"[{ranges}]", body))
            if hits / len(letters) > 0.05:
                return (
                    f"the transcript came back in {name}: {hits} of "
                    f"{len(letters)} letters are {name} script. Whisper locked "
                    "onto the wrong language, so no card can match it."
                )

    tokens = [t.lower() for t in _re.findall(r"[^\W\d_]+", body, _re.UNICODE)]
    if len(tokens) >= 40:
        hits = sum(1 for t in tokens if t in _ROMANCE_MARKERS)
        if hits / len(tokens) > 0.06:
            return (
                f"the transcript does not look like English: {hits} of "
                f"{len(tokens)} words are Portuguese/Spanish function words. "
                "Quoting it would mean publishing a translation as if it were "
                "the speaker's own words."
            )
    return None


def model_for_streamer(login: str, configured: str) -> str:
    """The Whisper model to use for this streamer.

    An English-only model on Portuguese audio produces plausible-looking
    nonsense rather than an error, so the choice is made per streamer instead
    of trusting one global setting.
    """
    if (login or "").strip().lower() not in NON_ENGLISH_STREAMERS:
        return configured
    if configured in ENGLISH_ONLY_MODELS:
        return MULTILINGUAL_FALLBACK
    return configured


def language_for_streamer(login: str) -> str | None:
    """Pin the language for known non-English streamers.

    Auto-detection on a watchparty flips mid-stream when an English clip plays,
    and each flip costs a chunk. The language is known, so it is stated.

    It is stated for the English clip channels too, and for the same reason in
    reverse: their clips embed trailers and caster feeds in other languages,
    and one of those at the head of the audio captures the whole transcript.
    """
    name = (login or "").strip().lower()
    if name in NON_ENGLISH_STREAMERS:
        return NON_ENGLISH_STREAMERS[name]
    if name in ENGLISH_CLIP_CHANNELS:
        return "en"
    return None


def transcribe_chunk_mlx(
    path: Path,
    offset_seconds: float,
    model_size: str = "distil-large-v3",
    language: str | None = None,
    vocab: str = "") -> tuple[str, list[Word]]:
    """Transcribe one chunk on Apple Silicon's GPU via MLX.

    Measured on an M1 Pro against faster-whisper on the same audio and model:
    10.8x realtime vs 4.2x, so a 4.5-hour VOD drops from ~64 minutes to ~25.
    Same word timestamps, same model weights, different compute backend.
    """
    try:
        import mlx_whisper
    except ImportError:
        raise TranscriptionError(
            "mlx-whisper is not installed; `uv pip install mlx-whisper` "
            "or set TRANSCRIBE_BACKEND=local"
        ) from None

    repo = MLX_MODELS.get(model_size, model_size)
    result = mlx_whisper.transcribe(
        str(path),
        path_or_hf_repo=repo,
        word_timestamps=True,
        initial_prompt=vocab or VALORANT_VOCAB,
        **({"language": language} if language else {}),
    )

    words: list[Word] = []
    texts: list[str] = []
    for segment in result.get("segments", []):
        texts.append(segment.get("text", ""))
        for word in segment.get("words") or []:
            token = (word.get("word") or "").strip()
            if not token:
                continue
            words.append(
                Word(
                    text=token,
                    start=float(word["start"]) + offset_seconds,
                    end=float(word["end"]) + offset_seconds,
                )
            )

    if not words:
        raise TranscriptionError(
            f"{path.name}: MLX returned no word timestamps; refusing to treat "
            "this chunk as verified"
        )
    return " ".join(t.strip() for t in texts).strip(), words


def transcribe_chunk_local(
    path: Path,
    offset_seconds: float,
    model_size: str = "small",
    language: str | None = None,
    vocab: str = "") -> tuple[str, list[Word]]:
    """Transcribe one chunk locally with faster-whisper (word timestamps on)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise TranscriptionError(
            "faster-whisper is not installed; `pip install faster-whisper` "
            "or set TRANSCRIBE_BACKEND=openai"
        ) from None

    model = _LOCAL_MODEL_CACHE.get(model_size)
    if model is None:
        log.info("loading local whisper model %s", model_size)
        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        _LOCAL_MODEL_CACHE[model_size] = model

    segments, _info = model.transcribe(  # type: ignore[attr-defined]
        str(path),
        word_timestamps=True,
        vad_filter=True,
        initial_prompt=vocab or VALORANT_VOCAB,
        **({"language": language} if language else {}),
    )

    words: list[Word] = []
    texts: list[str] = []
    for segment in segments:
        texts.append(segment.text)
        for word in getattr(segment, "words", None) or []:
            words.append(
                Word(
                    text=str(word.word).strip(),
                    start=float(word.start) + offset_seconds,
                    end=float(word.end) + offset_seconds,
                )
            )

    if not words:
        raise TranscriptionError("local transcription produced no word timestamps")
    return " ".join(t.strip() for t in texts).strip(), words


def transcribe_chunk(
    path: Path,
    offset_seconds: float,
    backend: str,
    api_key: str = "",
    model: str = "gpt-4o-transcribe",
    local_model: str = "small",
    duration_seconds: float | None = None,
    language: str | None = None,
    vocab: str = "",
) -> tuple[str, list[Word]]:
    """Dispatch to the configured backend.

    `vocab` is the prompt for THIS recording (see build_vocab). Empty falls
    back to the module-level list, so a caller that does not know who is
    speaking behaves exactly as before.
    """
    vocab = vocab or VALORANT_VOCAB
    if backend == "mlx":
        return transcribe_chunk_mlx(path, offset_seconds, local_model, language, vocab)
    if backend == "local":
        return transcribe_chunk_local(path, offset_seconds, local_model, language, vocab)
    if backend == "openai":
        if not api_key:
            raise TranscriptionError("OPENAI_API_KEY is required for the openai backend")
        return transcribe_chunk_openai(
            path, offset_seconds, api_key, model,
            billed_duration_seconds=duration_seconds)
    raise TranscriptionError(f"unknown transcription backend: {backend}")
