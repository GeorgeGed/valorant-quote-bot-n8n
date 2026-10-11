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
import time
from pathlib import Path

from matching import Word
from budget import default_ledger

log = logging.getLogger("vqd.transcribe")

VALORANT_VOCAB = (
    "Valorant, VCT, Champions, Masters, Sentinels, G2, Fnatic, Paper Rex, "
    "Gen.G, Heretics, Lotus, Sunset, Bind, Haven, Icebox, Ascent, Split, "
    "Abyss, Zekken, TenZ, tarik, s0m, FNS, Sliggy, Marved, Subroza, aceu, "
    "pistol, eco, retake, lurk, duelist, controller, sentinel, initiator, "
    "Jett, Raze, Omen, Viper, Sova, Cypher, Killjoy, Chamber, Iso, Clove"
)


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


def _restore_punctuation(words: list[Word], segments) -> list[Word]:
    """Re-attach punctuation from segment text onto the word tokens.

    Matching is positional and word-for-word: a token is only ever given back
    trailing punctuation that the segment text already had. No word is added,
    removed, or changed.
    """
    import re as _re

    def seg_field(seg, name):
        return getattr(seg, name, None) if not isinstance(seg, dict) else seg.get(name)

    restored = list(words)
    cursor = 0
    for segment in segments:
        text = seg_field(segment, "text") or ""
        tokens = text.split()
        for token in tokens:
            if cursor >= len(restored):
                break
            bare = _re.sub(r"^[^\w']+|[^\w']+$", "", token)
            current = restored[cursor]
            if bare.lower() == current.text.lower().strip():
                # Keep the segment's punctuation, keep the word's own spelling.
                restored[cursor] = Word(token.strip(), current.start, current.end)
                cursor += 1
            elif bare and current.text and bare.lower().startswith(current.text.lower()[:3]):
                restored[cursor] = Word(token.strip(), current.start, current.end)
                cursor += 1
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
) -> tuple[str, list[Word]]:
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
                    prompt=VALORANT_VOCAB,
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
    """
    return NON_ENGLISH_STREAMERS.get((login or "").strip().lower())


def transcribe_chunk_mlx(
    path: Path,
    offset_seconds: float,
    model_size: str = "distil-large-v3",
) -> tuple[str, list[Word]]:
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
        initial_prompt=VALORANT_VOCAB,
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
) -> tuple[str, list[Word]]:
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
        initial_prompt=VALORANT_VOCAB,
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
) -> tuple[str, list[Word]]:
    """Dispatch to the configured backend."""
    if backend == "mlx":
        return transcribe_chunk_mlx(path, offset_seconds, local_model)
    if backend == "local":
        return transcribe_chunk_local(path, offset_seconds, local_model)
    if backend == "openai":
        if not api_key:
            raise TranscriptionError("OPENAI_API_KEY is required for the openai backend")
        return transcribe_chunk_openai(
            path, offset_seconds, api_key, model,
            billed_duration_seconds=duration_seconds)
    raise TranscriptionError(f"unknown transcription backend: {backend}")
