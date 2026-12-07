"""Word-timed transcription for the politics lane.

The verbatim gate needs a real timestamp on every word, so a response without
them is refused rather than stored. Backend comes from POLITICS_ASR: "whisper-1"
(OpenAI, default) or "groq" (whisper-large-v3).

A transcript is one file, DATA/transcripts/<ep.id>.json, with keys words,
segments and seams. All times are absolute seconds into the episode. A seam is
where two uploaded parts were joined; "method": "timestamp" means the two parts
never agreed on the wording there, so a quote across that point is less sure.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
import tempfile
import unicodedata
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Sequence

from . import models, sources
from .models import Episode, TWord

_WORKER = str(models.REPO / "worker")
if _WORKER not in sys.path:
    sys.path.append(_WORKER)

from matching import Word, normalize_token  # noqa: E402

log = logging.getLogger("politics.asr")

# Groq never gets the vocab. Measured 9 November on four real openings: with any
# prompt, even 61 characters of names, whisper-large-v3 lost whole decode windows
# (holes of 20 to 58 seconds in unbroken speech, up to 79% of the words) and still
# heard "Barot" for Barrot. With no prompt the same audio had no such holes. A hole
# is worse than a misspelling, because words either side of it read as continuous.
BACKENDS = {
    "whisper-1": {
        "model": "whisper-1", "key_env": "OPENAI_API_KEY", "base_url": None, "sends_prompt": True,
    },
    "groq": {
        "model": "whisper-large-v3",
        "key_env": "GROQ_API_KEY",
        "base_url": "https://api.groq.com/openai/v1",
        "sends_prompt": False,
    },
}

# Whisper reads only the last 224 tokens of a prompt, so anything further back
# does nothing except risk a provider's length check. Groq counts this in bytes,
# so 896 characters of accented French names is refused with a 400.
_PROMPT_BYTES = 896
_SEGMENT_QUALITY = ("avg_logprob", "no_speech_prob", "compression_ratio")
# How far past the file's measured end a word may start. Past it the word is invented.
_END_TOLERANCE = 1.0

# The two parts of a seam must agree on this many words in a row before the join
# is trusted, and must place them within this many seconds of each other. The
# second test stops a phrase the speaker repeats from pairing with itself.
_MIN_SEAM_WORDS = 4
_MAX_SEAM_DRIFT = 2.0

_KEY_LIKE = re.compile(r"\b(?:gsk|sk)[-_][A-Za-z0-9*_-]{6,}")
_FRENCH_SPACED_MARK = re.compile(r"[\s  ]+([?!:;])")
# An apostrophe or a hyphen inside a word: "qu'il", "peut-être", "Est-ce".
_INNER_JOIN = re.compile(r"\w['\u2019\u02bc\-\u2010\u2011]\w")
# Measured 10 November: two of seven whisper-1 France Inter transcripts came back
# with one sentence end per 132 and 183 words (the other five: 17 to 23), so no
# quote edge could be proven. Both episodes open on a spoken list of names, and a
# prompt that was itself a comma list kept whisper writing one. The same prompt
# ending in a full stop gave the Villepin episode 248 sentence ends instead of 30.
# Decoding is deterministic: the same prompt twice gave the same 30.
_PROMPT_STYLE = 2
_STARVED_WORDS_PER_END = 60
_STARVED_MIN_WORDS = 400
_SENTENCE_END = (".", "?", "!", "\u2026")
_CLOSING = "\u00bb\"')\u201d\u2019"
# A segment's clock and its words' clock can differ a little at the edges.
_ELISION_SLACK_S = 2.0
_ELISION_MAX_PARTS = 6


class AsrError(RuntimeError):
    """No usable word-timed transcript was produced."""


@dataclass
class _Part:
    offset: float
    end: float
    words: list[TWord]
    segments: list[dict]


def transcribe(ep: Episode, vocab: str = "") -> list[TWord]:
    """Word-level transcript with absolute timestamps, cached per episode and backend."""
    backend = os.environ.get("POLITICS_ASR", "whisper-1").strip() or "whisper-1"
    if backend not in BACKENDS:
        raise AsrError(f"unknown POLITICS_ASR {backend!r}; expected one of {sorted(BACKENDS)}")
    config = BACKENDS[backend]
    cached = _cached(ep, backend)
    if cached is not None:
        words = _cached_words(cached)
        if not _redo(cached, config, words):
            return words
        # Made under the old comma-list prompt and unusable for sentence edges: once, again.
        log.warning(
            "%s: stored transcript has %d sentence ends in %d words; transcribing again with the current prompt",
            ep.id, sentence_ends(words), len(words),
        )
        _keep_starved(ep)

    client = _client(config)
    prompt = _prompt(vocab) if config["sends_prompt"] else ""
    parts = []
    for number, part in enumerate(sources.audio_parts(ep)):
        response = _call(client, config["model"], part.path, ep.lang, prompt, number)
        parts.append(_read_response(response, part, ep.lang, number))
    words, segments, seams = _join(parts)
    if prompt and punctuation_starved(words):
        log.warning("%s: whisper-1 wrote %d sentence ends in %d words; edges will not be provable",
                    ep.id, sentence_ends(words), len(words))

    data = {
        "episode_id": ep.id,
        "backend": backend,
        "model": config["model"],
        "lang": ep.lang,
        "vocab": vocab,
        "prompt_sent": bool(prompt),
        "prompt_style": _PROMPT_STYLE if prompt else 0,
        "parts": len(parts),
        "words": [asdict(word) for word in words],
        "segments": segments,
        "seams": seams,
    }
    _store(ep, backend, data)
    return words


def _redo(cached: dict, config: dict, words: Sequence[TWord]) -> bool:
    """A stored transcript made under the old comma-list prompt and unusable for sentence edges."""
    return bool(config["sends_prompt"] and cached.get("prompt_style") != _PROMPT_STYLE and punctuation_starved(words))


def will_call(ep: Episode, backend: str) -> bool:
    """Whether transcribe() would pay the provider for this episode, for the run's cost line."""
    if backend not in BACKENDS:
        return False
    cached = _cached(ep, backend)
    return cached is None or _redo(cached, BACKENDS[backend], _cached_words(cached))


def transcript_path(ep: Episode) -> Path:
    return models.DATA / "transcripts" / f"{sources._safe_id(ep.id)}.json"


def load_segments(ep: Episode) -> list[dict]:
    """The stored segment list: {start, end, text}, absolute seconds."""
    data = _read(transcript_path(ep))
    if data is None:
        raise AsrError(f"{ep.id}: no usable transcript on disk")
    return data["segments"]


def _prompt(vocab: str) -> str:
    """The end of the vocab, in whole names, inside the provider's byte limit, closed by a full stop.

    Whisper writes in the style of its prompt, and a bare comma list let it write
    a 20-minute interview with no full stops: see _PROMPT_STYLE.
    """
    text = (vocab or "").strip().rstrip(",").strip()
    if not text:
        return ""
    limit = _PROMPT_BYTES - 1
    encoded = text.encode("utf-8")
    if len(encoded) > limit:
        tail = encoded[-limit:].decode("utf-8", "ignore")
        comma = tail.find(", ")
        text = tail[comma + 2 :] if comma != -1 else tail
    return text if text.endswith(_SENTENCE_END) else text + "."


def sentence_ends(words) -> int:
    return sum(1 for w in words if w.text.strip().rstrip(_CLOSING).endswith(_SENTENCE_END))


def punctuation_starved(words) -> bool:
    """Too few sentence ends for any quote edge to be proven."""
    real = [w for w in words if w.text.strip()]
    if len(real) < _STARVED_MIN_WORDS:
        return False
    return len(real) / max(sentence_ends(real), 1) > _STARVED_WORDS_PER_END


def _keep_starved(ep: Episode) -> None:
    """The transcript about to be replaced, kept beside it for anyone checking the redo."""
    primary = transcript_path(ep)
    try:
        primary.with_name(f"{ep.id}.starved.json").write_bytes(primary.read_bytes())
    except OSError:
        pass


def _client(config: dict):
    key = os.environ.get(config["key_env"], "").strip()
    if not key:
        raise AsrError(f"{config['key_env']} is not set")
    from openai import OpenAI  # imported here so feed-only use needs no SDK

    options = {"api_key": key, "timeout": 900.0, "max_retries": 3}
    if config["base_url"]:
        options["base_url"] = config["base_url"]
    return OpenAI(**options)


def _call(client, model: str, path: Path, lang: str, prompt: str, number: int):
    options = {
        "model": model,
        "response_format": "verbose_json",
        "timestamp_granularities": ["word", "segment"],
        "language": lang,
    }
    if prompt:
        options["prompt"] = prompt
    try:
        with path.open("rb") as audio:
            return client.audio.transcriptions.create(file=audio, **options)
    except Exception as exc:
        detail = _KEY_LIKE.sub("[redacted]", str(exc))[:500]
        raise AsrError(
            f"{model} failed on part {number}: {type(exc).__name__}: {detail}"
        ) from None


def _read_response(response, part: sources.AudioPart, lang: str, number: int) -> _Part:
    data = _as_dict(response)
    raw_words = data.get("words") or []
    raw_segments = data.get("segments") or []
    if not raw_words:
        raise AsrError(f"part {number}: response has no word timestamps")
    if not raw_segments:
        raise AsrError(f"part {number}: response has no segments")

    words: list[Word] = []
    for raw in map(_as_dict, raw_words):
        text = str(raw.get("word") or raw.get("text") or "").strip()
        start, end = _time(raw.get("start")), _time(raw.get("end"))
        if start is None or end is None or end < start:
            raise AsrError(f"part {number}: a word has no usable timestamp")
        if text and start < part.seconds + _END_TOLERANCE:
            words.append(Word(text, start, end))
    if not words or all(w.start == 0 and w.end == 0 for w in words):
        raise AsrError(f"part {number}: response is effectively timestamp-free")

    segments = []
    for raw in map(_as_dict, raw_segments):
        start, end = _time(raw.get("start")), _time(raw.get("end"))
        if start is None or end is None or end < start:
            raise AsrError(f"part {number}: a segment has no usable timestamp")
        # Whisper invents a sign-off after the audio stops ("Sous-titrage Société
        # Radio-Canada" at 1,330s of a 1,301s file). No real word can be there.
        if start >= part.seconds + _END_TOLERANCE:
            continue
        segment = {"start": start, "end": end, "text": str(raw.get("text") or "").strip()}
        segment.update({k: raw[k] for k in _SEGMENT_QUALITY if raw.get(k) is not None})
        segments.append(segment)

    words = _rejoined(_restored(words, segments, lang), segments, lang)
    offset = part.offset
    return _Part(
        offset=offset,
        end=offset + part.seconds,
        words=[
            TWord(w.text, round(w.start + offset, 3), round(w.end + offset, 3)) for w in words
        ],
        segments=[
            {**s, "start": round(s["start"] + offset, 3), "end": round(s["end"] + offset, 3)}
            for s in segments
        ],
    )


def _closed(segments: list[dict]) -> list[dict]:
    """French sets ? ! : ; off with a space; each would be a token of its own."""
    return [{**s, "text": _FRENCH_SPACED_MARK.sub(r"\1", s["text"])} for s in segments]


def _restored(words, segments: list[dict], lang: str):
    """whisper-1's word array has no punctuation or capitals; its segments do."""
    from transcribe import _restore_punctuation

    if lang != "fr":
        return _restore_punctuation(words, segments)
    # Closing the gap attaches the mark to its word; the restorer drops a lone one.
    return _restore_punctuation(words, _closed(segments))


def _letters(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _rejoined(words: list[Word], segments: list[dict], lang: str) -> list[Word]:
    """French elisions and hyphenated compounds put back in one piece, as the segment text writes them.

    whisper-1's word array cuts "qu'il" into "qu" and "il", and the restorer can
    match neither half to the segment's "qu'il". So the words read "qu il", and a
    sentence ending on such a pair ("aujourd hui") loses its full stop. It cuts
    hyphens the same way: measured 10 November on a whisper-1 France Inter
    transcript, the segments wrote "peut-être" 7 times and "Est-ce" 7 times and the
    word array split every one, so cards read "peut être" and "Est ce que". Only runs
    the segment text itself writes as one word are joined, and only when their
    letters are exactly that word's, so "M. Macron" stays two words and nothing is
    respelled. The joined word runs from its first part's start to its last's end.
    """
    if lang != "fr":
        return words
    from transcribe import _segment_tokens

    keys = [_letters(w.text) for w in words]
    joins: list[tuple[int, int, str]] = []
    cursor = 0
    for segment in _closed(segments):
        low, high = segment["start"] - _ELISION_SLACK_S, segment["end"] + _ELISION_SLACK_S
        for _, tail, spelling in _segment_tokens([segment]):
            spelling = spelling.strip("'\u2019\u02bc")
            if not _INNER_JOIN.search(spelling):
                continue
            run = _elided_run(words, keys, _letters(spelling), cursor, low, high)
            if run is None:
                continue
            first, last = run
            cursor = last + 1
            if last > first:
                joins.append((first, last, spelling + tail))
    if not joins:
        return words

    out: list[Word] = []
    at = 0
    for first, last, text in joins:
        out += words[at:first]
        out.append(Word(text, words[first].start, words[last].end))
        at = last + 1
    return out + words[at:]


def _elided_run(words, keys, target, cursor, low, high) -> tuple[int, int] | None:
    """The first run of words inside the window whose letters spell `target`."""
    for first in range(cursor, len(words)):
        if words[first].start > high:
            return None
        if words[first].start < low or not keys[first] or not target.startswith(keys[first]):
            continue
        spelled = ""
        for last in range(first, min(first + _ELISION_MAX_PARTS, len(words))):
            spelled += keys[last]
            if spelled == target:
                return first, last
            if not target.startswith(spelled):
                break
    return None


def _join(parts: list[_Part]) -> tuple[list[TWord], list[dict], list[dict]]:
    words = list(parts[0].words)
    segments = list(parts[0].segments)
    seams: list[dict] = []
    previous_end = parts[0].end
    for part in parts[1:]:
        keep, resume, method = _seam(words, previous_end, part)
        at = part.words[resume].start if resume < len(part.words) else previous_end
        words = words[:keep] + part.words[resume:]
        segments = [s for s in segments if s["start"] < at]
        segments += [s for s in part.segments if s["start"] >= at]
        seams.append({"at": round(at, 3), "method": method})
        previous_end = part.end
    return words, segments, seams


def _seam(kept: list[TWord], previous_end: float, part: _Part) -> tuple[int, int, str]:
    """Where to stop the earlier words and resume the later part.

    Both passes heard the overlap, and their timestamps disagree by more than a
    short word lasts, so a join on time alone can double a word or lose one. A
    transcript with a doubled word would then pass the verbatim gate. The join
    is made on a word both passes agree on, away from the audio edges.
    """
    tail_at = _first_at(kept, part.offset)
    tail = kept[tail_at:]
    head = [w for w in part.words if w.start <= previous_end]
    tail_tokens = [normalize_token(w.text) for w in tail]
    head_tokens = [normalize_token(w.text) for w in head]
    match = SequenceMatcher(None, tail_tokens, head_tokens, autojunk=False).find_longest_match(
        0, len(tail_tokens), 0, len(head_tokens)
    )
    real = sum(1 for token in tail_tokens[match.a: match.a + match.size] if token)
    if real >= _MIN_SEAM_WORDS:
        middle = match.size // 2
        first, second = tail[match.a + middle], head[match.b + middle]
        if abs(first.start - second.start) <= _MAX_SEAM_DRIFT:
            return tail_at + match.a + middle, match.b + middle, "aligned"

    log.warning("seam at %.1fs could not be aligned on wording", part.offset)
    midpoint = (part.offset + previous_end) / 2
    return _first_at(kept, midpoint), _first_at(part.words, midpoint), "timestamp"


def _first_at(words: list[TWord], seconds: float) -> int:
    return next((i for i, w in enumerate(words) if w.start >= seconds), len(words))


def _as_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    dump = getattr(value, "model_dump", None)
    return dump() if callable(dump) else vars(value)


def _time(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


# ---------------------------------------------------------------- cache


def _words_of(data: dict) -> list[TWord]:
    return [TWord(w["text"], float(w["start"]), float(w["end"])) for w in data["words"]]


def _cached_words(data: dict) -> list[TWord]:
    """A stored transcript's words, with today's French joins applied.

    Transcripts are stored after joining, so one paid for before a join rule
    existed would keep the old split words. The stored words and segments are both
    absolute times, and joining twice changes nothing, so the rule runs again here.
    """
    words = _words_of(data)
    if data.get("lang") != "fr":
        return words
    joined = _rejoined([Word(w.text, w.start, w.end) for w in words], data.get("segments") or [], "fr")
    return [TWord(w.text, float(w.start), float(w.end)) for w in joined]


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        _words_of(data)
        if not data["words"] or not isinstance(data["segments"], list):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return data


def _sibling(ep: Episode, backend: str) -> Path:
    return transcript_path(ep).with_name(f"{ep.id}.{backend}.json")


def _cached(ep: Episode, backend: str) -> dict | None:
    """Only ever a transcript from this backend.

    Handing back the other backend's words would make a Groq-versus-whisper test
    report two identical transcripts. Switching keeps the transcript already paid
    for, under a backend-named sibling, and switching back restores it.
    """
    primary = transcript_path(ep)
    current = _read(primary)
    if current is not None and current.get("backend") == backend:
        return current
    other = _sibling(ep, backend)
    saved = _read(other)
    if saved is None or saved.get("backend") != backend:
        return None
    _set_aside(ep, current)
    os.replace(other, primary)
    return saved


def _set_aside(ep: Episode, current: dict | None) -> None:
    if current is not None and current.get("backend") in BACKENDS:
        os.replace(transcript_path(ep), _sibling(ep, current["backend"]))


def _store(ep: Episode, backend: str, data: dict) -> None:
    primary = transcript_path(ep)
    primary.parent.mkdir(parents=True, exist_ok=True)
    current = _read(primary)
    if current is not None and current.get("backend") != backend:
        _set_aside(ep, current)
    handle, temporary = tempfile.mkstemp(dir=primary.parent, prefix=f".{ep.id}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False)
        os.replace(temporary, primary)
    finally:
        Path(temporary).unlink(missing_ok=True)
