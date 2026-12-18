#!/usr/bin/env python3
"""Single-VOD processing pipeline.

    python pipeline.py https://www.twitch.tv/videos/123456 --streamer tarik --dry-run

Order of operations, and why:
  download -> chunk (with overlap) -> transcribe (word timestamps)
  -> merge words -> market context -> model proposals -> DETERMINISTIC MATCH
  -> safety filters -> dedupe -> rank -> cap -> ingest

The match step is the hinge: a proposal that cannot be located in the real
transcript words is dropped, and every surviving quote's wording and timestamps
come from those words rather than from the model.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from audio import (  # noqa: E402
    AudioError,
    Chunk,
    audio_hours,
    download_audio,
    ensure_tools,
    split_audio,
    validate_vod_url,
    work_directory,
)
from config import Config, load_config, parse_speaker_weights  # noqa: E402
from dashboard import DashboardClient, DashboardError  # noqa: E402
from editorial import compose_card, validate_lead_in  # noqa: E402
from markets import compact_market_json, fetch_valorant_markets  # noqa: E402
from matching import Word, dedupe_matches, find_quote, merge_overlapping_words  # noqa: E402
from stitch import stitch_adjacent_quotes  # noqa: E402
from topic import not_a_card_subject, pub_game_or_cosmetics  # noqa: E402
from quotes import (  # noqa: E402
    EditorialStyle,
    QuoteModelError,
    build_prompt,
    propose_candidates,
    set_run_id,
)
from safety import (  # noqa: E402
    check_candidate,
    commentary_score,
    is_low_value_ranked_play,
    is_running_commentary,
    rank_score,
    review_flags,
)
from expand import expand_batch  # noqa: E402
from context_repair import repair_batch  # noqa: E402
from substance import (  # noqa: E402
    is_one_liner,
    MIN_LINES,
    beat_evidence,
    ends_mid_sentence,
    is_mood_without_example,
    is_off_topic,
    lacks_substance,
    lead_in_overreaches,
    reads_as_a_run_on,
    subject_flag,
    claim_flag,
    fragment_flag,
    unpunctuated_card_note,
    swallowed_question_note,
)
from transcribe import (  # noqa: E402
    TranscriptionError,
    language_for_streamer,
    model_for_streamer,
    build_vocab,
    transcribe_chunk,
    transcript_language_warning,
)
from twitch import TwitchClient, TwitchError, extract_vod_id  # noqa: E402

log = logging.getLogger("vqd.pipeline")

# How many over-budget chunks before a VOD is abandoned. Three consecutive
# overruns is a degraded backend, not a hard passage of audio.
MAX_SLOW_CHUNKS = int(os.environ.get("MAX_SLOW_CHUNKS", "3"))


@dataclass
class PipelineResult:
    vod_id: str
    streamer: str
    stream_title: str
    vod_url: str
    processed_hours: float
    quotes: list[dict] = field(default_factory=list)
    transcript_segments: list[dict] = field(default_factory=list)
    rejections: dict[str, int] = field(default_factory=dict)
    rejected_samples: list[dict] = field(default_factory=list)
    chunk_failures: int = 0
    words_transcribed: int = 0
    # Why a run produced less than it looks like it should have. Never sent to
    # the dashboard: this is for whoever reads the run, not for a card.
    warnings: list[str] = field(default_factory=list)

    def payload(self, x_handle: str | None, run_id: str | None) -> dict:
        return {
            "streamer": self.streamer,
            "xHandle": x_handle,
            "vodId": self.vod_id,
            "processedHours": self.processed_hours,
            "runId": run_id,
            "quotes": [
                {k: v for k, v in q.items() if k not in {"_rank", "_editorial"}}
                for q in self.quotes
            ],
        }


# Rejected quotes from the most recent extract_candidates run, for auditing
# which gate threw what away.
LAST_REJECTED_SAMPLES: list = []


def clip_gates_relaxed(stream_title: str | None) -> bool:
    """Three filters written for Twitch chatter, loosened for YouTube clips only.

    Measured across 131 clips of two minutes or more: 32% of what the model
    proposed survived, and ranked_chatter, no_substance and run_on made 81% of
    the rejections. They were discarding lines like "There's no way T1 is
    beating either of these teams". A clip channel has already cut the talking
    out of a stream, so there is no lobby chat left to filter.

    Off unless VQD_CLIP_GATES=relaxed.
    """
    return (os.environ.get("VQD_CLIP_GATES") in ("relaxed", "dense")
            and (stream_title or "").startswith("CURATED CLIP TOPIC:"))


def panel_question(stream_title: str | None) -> str:
    """The question a panel answer was given to (panel_answers.py puts it in the title), or ''.

    It is transcript text, checked to name the speaker, so a lead-in may lean
    on it: "on leaving Gentle Mates" is supported by "How did you go from
    Gentlemates to Fnatic?" even when the answer only says "the management".
    """
    title = stream_title or ""
    if not title.startswith("CURATED CLIP TOPIC:") or " | asked " not in title:
        return ""
    return title.split(" | asked ", 1)[1].split(":", 1)[-1].strip()


def _note(rejections: dict[str, int], reason: str, quote: str = "",
          lead_in: str = "", samples: list | None = None) -> None:
    rejections[reason] = rejections.get(reason, 0) + 1
    # Keep the text, not just the tally. "53 rejected for naming no subject"
    # is unactionable; seeing the 53 quotes shows immediately whether the gate
    # is right or eating good cards. Capped so a batch file stays readable.
    if samples is not None and quote and len(samples) < 60:
        samples.append({"reason": reason, "quote": quote[:300],
                        "leadIn": lead_in[:120]})


def run_warnings(result: PipelineResult, words: list[Word]) -> list[str]:
    """What a reader of this run needs told that the card count cannot say.

    A VOD that returns nothing looks exactly like a streamer who said nothing
    worth quoting, and on 30 September 2026 that is what four passes over the
    same 83-second FNS clip looked like: 0, 1, 0, 1 cards, with up to five
    candidates a pass dying on a single rail. The counts were in the result
    JSON the whole time and nobody was told. George had already named this
    failure on the news side — "the copy validator drops good stories with
    nobody told" — so it is not left to be rediscovered here.
    """
    notes: list[str] = []

    # Before anything about beats or counts: is this even English? A transcript
    # in the wrong language cannot match a single card, so it produces zero
    # quotes AND zero rejections — the quietest failure the desk has.
    wrong_language = transcript_language_warning(" ".join(w.text for w in words))
    if wrong_language:
        notes.append(wrong_language)

    beats = beat_evidence(
        " ".join(w.text for w in words), [(w.start, w.end) for w in words]
    )
    if words and not beats.punctuated:
        if beats.timed:
            lost = "no sentence punctuation at all"
            read_from = "the speaker's own pauses in the word timestamps"
        else:
            lost = ("no sentence punctuation at all and a word alignment with "
                    "no pauses in it")
            read_from = "nothing, so the run-on rail was stood down"
        notes.append(
            f"transcript quality: {len(words)} words came back with {lost}. "
            f"Sentence beats were read from {read_from}. Cards from this VOD "
            "have no line breaks of their own."
        )

    if not result.quotes and result.rejections:
        total = sum(result.rejections.values())
        ranked = sorted(result.rejections.items(), key=lambda kv: (-kv[1], kv[0]))
        notes.append(
            f"0 cards from {total} candidate(s): every one was rejected — "
            + ", ".join(f"{reason}={count}" for reason, count in ranked)
        )
        # The counts alone do not say whether the rail was right. The quote it
        # threw away does, so the biggest reason shows its work.
        top_reason = ranked[0][0]
        for sample in result.rejected_samples:
            if sample.get("reason") == top_reason:
                notes.append(
                    f"biggest reason was {top_reason}, e.g. "
                    f'"{(sample.get("quote") or "")[:180]}"'
                )
                break

    return notes


def transcribe_chunks(
    chunks: list[Chunk], cfg: Config, streamer: str = "", title: str = ""
) -> tuple[list[Word], list[dict], int]:
    """Transcribe every chunk. Returns (merged words, segments, failures).

    A chunk that fails after retries is skipped rather than aborting the VOD,
    but it is counted so the run can be reported as partial.

    Elapsed time per chunk is checked against a budget. A wedged backend once
    sat on a multiprocessing deadlock for nine hours with nothing in the log to
    say so; a slow chunk is now visible in the run output.
    """
    # One prompt for the whole recording, built from who is speaking and what
    # the title says it is about. Whisper reads 223 tokens and the roster holds
    # 321 handles, so a fixed list can never be the right list — see
    # transcribe.build_vocab for the measurement.
    vocab = build_vocab(streamer, title)

    per_chunk: list[tuple[float, list[Word]]] = []
    segments: list[dict] = []
    failures = 0
    slow_chunks = 0
    chunk_budget = float(os.environ.get("CHUNK_TIMEOUT_SECONDS", "900"))

    for chunk in chunks:
        log.info(
            "transcribing chunk %d/%d (offset %.0fs)",
            chunk.index + 1,
            len(chunks),
            chunk.offset_seconds,
        )
        started = time.monotonic()
        try:
            text, words = transcribe_chunk(
                chunk.path,
                chunk.offset_seconds,
                backend=cfg.transcribe_backend,
                api_key=cfg.openai_api_key,
                model=cfg.transcribe_model,
                # distil-large-v3 is English-only and does not fail on other
                # languages — it half-translates and then degenerates into
                # "camp camp camp". Non-English streamers get multilingual
                # weights instead.
                vocab=vocab,
                local_model=model_for_streamer(
                    streamer, cfg.local_whisper_model),
                # And the LANGUAGE is pinned, not auto-detected. Whisper picks
                # per chunk, so a Korean reveal trailer at the head of a
                # ValoCook clip took the English commentary with it and the
                # batch came back empty. language_for_streamer existed for
                # exactly this and was only ever called by the tests.
                language=language_for_streamer(streamer),
                duration_seconds=chunk.duration_seconds,
            )
        except TranscriptionError as exc:
            failures += 1
            log.error("chunk %d failed: %s", chunk.index, exc)
            continue

        elapsed = time.monotonic() - started
        if elapsed > chunk_budget:
            log.warning(
                "chunk %d took %.0fs against a %.0fs budget — backend may be degraded",
                chunk.index,
                elapsed,
                chunk_budget,
            )
            slow_chunks += 1
            # A warning alone does not stop anything. One johnqt VOD spent two
            # hours on a 90-minute section — mlx was live on the GPU, not
            # deadlocked, but stuck in a repetition loop it would never leave.
            # Unattended overnight that starves every streamer behind it, so
            # after repeated overruns this VOD is abandoned and the run moves
            # on with whatever it has.
            if slow_chunks >= MAX_SLOW_CHUNKS:
                log.error(
                    "%d chunks exceeded the time budget — abandoning this VOD "
                    "so the remaining streamers still get processed",
                    slow_chunks,
                )
                break

        per_chunk.append((chunk.offset_seconds, words))
        segments.append(
            {
                "segmentIndex": chunk.index,
                "startSeconds": chunk.offset_seconds,
                "endSeconds": chunk.offset_seconds + chunk.duration_seconds,
                "text": text,
                "words": [
                    {"text": w.text, "start": round(w.start, 3), "end": round(w.end, 3)}
                    for w in words
                ],
            }
        )

    merged = merge_overlapping_words(per_chunk)
    return merged, segments, failures


def transcript_text_for_window(words: list[Word], start: int, end: int) -> str:
    return " ".join(w.text for w in words[start:end])


def speaker_weight(cfg: Config, streamer: str) -> float:
    """How much more room this speaker gets. 1.0 for everybody not listed.

    George, 27 September 2026, on FNS: "his quotes perform the best and i believe we are missing key quotes
    from him ... everybody else is good to keep, so we just end up with more quotes". A weight above one
    therefore ADDS: more proposals per window, a bigger per-VOD cap, a higher rank. It never subtracts from
    anyone else, because nothing here is a share of a fixed pot.
    """
    weights = parse_speaker_weights(getattr(cfg, "speaker_weights", "") or "")
    return weights.get(str(streamer or "").strip().lower(), 1.0)


def extract_candidates(
    words: list[Word],
    streamer: str,
    stream_title: str,
    cfg: Config,
    style: EditorialStyle,
    market_json: list[dict],
    market_as_of: str,
    window_words: int = 2200,
    streamer_handle: str = "",
    source_name: str = "",
    is_own_stream: bool = True,
) -> tuple[list[dict], dict[str, int]]:
    """Propose, then deterministically verify, candidates across the transcript."""
    rejections: dict[str, int] = {}
    # The rejected quotes themselves, so a gate can be judged by what it
    # throws away rather than by its count.
    rejected_samples: list[dict] = []
    # Exposed on the module rather than squeezed into the counts dict,
    # which is typed dict[str, int] and read as such by callers.
    globals()["LAST_REJECTED_SAMPLES"] = rejected_samples
    verified: list[dict] = []

    if not words:
        return [], {"no_transcript_words": 1}

    # Full text lets the lexicon prove an if_confirmed repair from elsewhere in
    # the same document (TenZ saying "Clove" correctly licenses fixing "Cloak").
    full_text = " ".join(w.text for w in words)

    # Where this transcript's sentence beats can be read from, decided once for
    # the whole document rather than per quote. A span with no full stop in it
    # means one thing in a punctuated transcript and nothing at all in a
    # transcript that has no full stops anywhere.
    beats = beat_evidence(full_text, [(w.start, w.end) for w in words])
    if not beats.punctuated:
        log.warning(
            "%s: the transcriber returned %d words with no sentence "
            "punctuation at all%s — sentence beats are being read from %s",
            streamer,
            len(words),
            "" if beats.timed else " and a word alignment with no pauses in it",
            "word pauses" if beats.timed else "nothing; the run-on rail is stood down",
        )

    # Windows mirror the chunking idea at the text level, with overlap so a
    # quote near a window edge is still seen whole by the model.
    stride = max(1, window_words - 200)
    for start in range(0, len(words), stride):
        end = min(len(words), start + window_words)
        if end - start < 50:
            break
        chunk_text = transcript_text_for_window(words, start, end)
        offset = words[start].start

        prompt = build_prompt(
            streamer=streamer,
            stream_title=stream_title,
            transcript_text=chunk_text,
            chunk_offset=offset,
            market_json=market_json,
            market_as_of=market_as_of,
            style=style,
        )
        proposals = propose_candidates(
            prompt,
            backend=cfg.quote_backend,
            openai_key=cfg.openai_api_key,
            anthropic_key=cfg.anthropic_api_key,
            openai_model=cfg.quote_model,
            anthropic_model=cfg.anthropic_quote_model,
            # A weighted speaker is asked for more per window: the cap was the
            # thing throwing away his quotes, not the quality gates.
            limit=round(cfg.max_proposals_per_chunk * speaker_weight(cfg, streamer)),
        )
        log.info(
            "window %.0fs-%.0fs: %d proposals",
            offset,
            words[end - 1].end,
            len(proposals),
        )

        for proposal in proposals:
            # THE HINGE: locate the proposal in the real transcript words.
            match = find_quote(
                proposal["exact_quote"],
                words[start:end],
                min_score=cfg.min_transcript_match,
            )
            if match is None:
                # No match means there is no verbatim text to keep — record
                # what the MODEL proposed, which is what failed to verify.
                _note(rejections, "no_transcript_match",
                      proposal.get("exact_quote", ""),
                      proposal.get("lead_in", ""), rejected_samples)
                continue

            # WHAT IT IS ABOUT. George, 25 Nov 2026: "pros talking about ranked or
            # skins is just useless". The model labels the subject; the deterministic
            # backstop catches ranked/skins/stream talk that names nobody in the scene.
            off_subject = not_a_card_subject(proposal.get("subject", ""))
            if off_subject:
                _note(rejections, f"off_subject:{off_subject}", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue
            pub, pub_why = pub_game_or_cosmetics(match.verbatim_quote,
                                                 proposal.get("lead_in", ""), streamer)
            if pub:
                _note(rejections, "off_subject:ranked or skins talk", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue

            # Running commentary is a moment, not a take. A card is a
            # context-free object and play-by-play cannot survive being one.
            if is_running_commentary(match.verbatim_quote):
                _note(rejections, "running_commentary", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue
            low_value_ranked, ranked_why = is_low_value_ranked_play(
                match.verbatim_quote
            )
            relaxed: list[str] = []
            if low_value_ranked and clip_gates_relaxed(stream_title):
                relaxed.append("ranked_chatter")
                low_value_ranked = False
            if low_value_ranked:
                _note(
                    rejections,
                    f"ranked_chatter:{ranked_why}",
                    match.verbatim_quote,
                    proposal.get("lead_in", ""),
                    rejected_samples,
                )
                continue
            if not proposal.get("is_standalone_take", True):
                _note(rejections, "model_flagged_not_standalone", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue

            lead_ok, lead_reason = validate_lead_in(proposal["lead_in"])
            if not lead_ok:
                _note(rejections, f"lead_in:{lead_reason.split(';')[0]}", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue

            # Does the quote actually say something? Two cards were rejected by
            # the editor for describing nothing a reader could see, and for a
            # lead-in that supplied context the quote never gave.
            thin, thin_why = lacks_substance(match.verbatim_quote,
                                             proposal["lead_in"],
                                             streamer=streamer)
            if thin and clip_gates_relaxed(stream_title) and thin_why.startswith("makes no checkable claim"):
                relaxed.append("no_claim")
                thin = False
            if thin:
                _note(rejections, f"no_substance:{thin_why.split('(')[0].strip()}", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue
            over, over_why = lead_in_overreaches(
                proposal["lead_in"],
                f"{match.verbatim_quote} {panel_question(stream_title)}".strip())
            if over:
                _note(rejections, "lead_in_overreaches", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue
            # Sparse transcription punctuation produces unreadable run-ons that
            # still pass every verbatim check, because every word is real. The
            # evidence is passed in so the quote is judged on the beats the
            # TRANSCRIPT can actually show — punctuation where there is some,
            # the speaker's own pauses where there is not, and neither where
            # whisper returned a flat alignment too.
            run_on, run_on_why = reads_as_a_run_on(
                match.verbatim_quote,
                word_times=[(w.start, w.end) for w in match.words],
                evidence=beats,
            )
            if run_on and clip_gates_relaxed(stream_title) and run_on_why.startswith("no sentence break"):
                relaxed.append("run_on")
                run_on = False
            if run_on:
                # Key on the stable label, not the prose: a word count in the
                # key would give every dropped quote a bucket of its own and
                # the reason tally would stop meaning anything.
                log.info("run-on rejected: %s", run_on_why)
                _note(rejections, f"run_on:{run_on_why.split(':')[0]}",
                      match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue
            # One line is not a card: "i want my quote deck to provide quotes
            # that are multiple lines, not just one line". Measured on the
            # 2026-10-12 deck, 88 of 99 cards rendered as a single line.
            #
            # It runs LAST of the content rails on purpose. A run-on or a
            # mid-thought cut is a more specific diagnosis, and keying the
            # rejection on the vaguer one would hide why the picker is failing.
            short, short_why = is_one_liner(match.verbatim_quote)
            if short:
                _note(rejections, f"one_liner:{short_why}", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue
            # A span cut one word short of its object leaves the reader hanging,
            # and completing it would mean inventing words.
            hanging, hanging_why = ends_mid_sentence(match.verbatim_quote)
            if hanging:
                _note(rejections, "unfinished:ends mid-thought", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue
            # This is a VALORANT quote account. Streamers talk about everything
            # for hours, and a sharp take about YouTube monetisation is still
            # noise here — unless the speaker is someone the audience follows
            # for himself, which is why the streamer is passed in.
            off, off_why = is_off_topic(match.verbatim_quote, proposal["lead_in"],
                                        streamer=streamer)
            if off:
                _note(rejections, "off_topic:not about VALORANT", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue
            # A feeling about himself with no example is what the editor
            # rejected twice: "what is the example? we aren't describing
            # anything here."
            mood, mood_why = is_mood_without_example(
                match.verbatim_quote, proposal["lead_in"]
            )
            if mood:
                _note(rejections, "mood:no example attached", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue

            # Assemble the card in code. The model never formats one.
            card = compose_card(
                speaker=streamer_handle or streamer,
                lead_in=proposal["lead_in"],
                quote=match.verbatim_quote,
                source_name=source_name,
                is_own_stream=is_own_stream,
                full_transcript=full_text,
                closer=proposal.get("closer", ""),
                # Who the model says the speaker meant. Identification only:
                # it buys a flag beside the transcript's own word, never an
                # edit to it. Validated against the roster in compose_card.
                people=proposal.get("people") or (),
            )

            if not card.postable:
                _note(rejections, f"blocked:{','.join(card.blocks)}", match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue

            accepted, reason = check_candidate(
                card.quote,
                card.text,
                banned_terms=style.banned_terms,
                profanity_allowed=style.profanity_allowed,
                max_draft_chars=4000,  # the card is the post; X Premium ceiling
            )
            if not accepted:
                _note(rejections, reason, match.verbatim_quote,
                      proposal.get("lead_in", ""), rejected_samples)
                continue

            # Sensitive content the editor decides on, rather than code:
            # a slur reads badly on a brand account but is his call, and
            # "I think they threw that series" is a real esports take.
            review_notes = review_flags(card.quote, card.text)
            subject_note = subject_flag(card.quote, card.lead_in)
            if subject_note:
                review_notes = review_notes + [subject_note]
            # Both of these were holds until 29 October 2026 and both were
            # wrong far more often than they were right. They say their piece
            # on the card now instead of deciding for the editor.
            claim_note = claim_flag(card.quote)
            if claim_note:
                review_notes = review_notes + [claim_note]
            fragment_note = fragment_flag(card.quote)
            if fragment_note:
                review_notes = review_notes + [fragment_note]
            # A card the rail now passes on an unpunctuated transcript has no
            # beats for compose_card to break on, so it ships as one block.
            # Say so rather than letting it look like a styling choice.
            beatless = unpunctuated_card_note(card.quote, beats)
            if beatless:
                review_notes = review_notes + [beatless]
            # Three sentences cross a speaker turn more often than one did.
            # The TITLE has to reach the rail. The co-host half of this note is
            # a claim about the SOURCE, and without the title it was asserted
            # from a question mark: 442 of 4,748 stored cards, 190 of them on a
            # stream the register calls solo.
            asked = swallowed_question_note(card.quote, stream_title)
            if asked:
                review_notes = review_notes + [asked]

            has_market = bool(proposal.get("market_title"))
            commentary_hits, take_hits = commentary_score(card.quote)
            # Cards ship on a daily cycle, so a quote that only makes sense to
            # someone who watched the match today is worthless by the time it
            # posts. Shelf life is weighted heavily for that reason.
            shelf_life = proposal.get("shelf_life", "days")
            shelf_weight = {
                "evergreen": 1.40,
                "weeks": 1.20,
                "days": 1.00,
                "hours": 0.55,
            }.get(shelf_life, 1.0)
            verified.append(
                {
                    "vodUrl": "",  # filled by the caller
                    "streamTitle": stream_title,
                    "startSeconds": match.start_seconds,
                    "endSeconds": match.end_seconds,
                    "verbatimQuote": card.quote,
                    "gateRelaxed": relaxed,
                    "tweetDraft": card.text,
                    "leadIn": card.lead_in,
                    "closer": card.closer,
                    "shelfLife": shelf_life,
                    "context": proposal["context"] or "No context supplied.",
                    "reason": proposal.get("reason", ""),
                    "subject": proposal.get("subject", ""),
                    "marketTitle": proposal.get("market_title"),
                    "marketProbability": proposal.get("market_probability"),
                    "marketAsOf": market_as_of if has_market else None,
                    # Honest: audio presence is not speaker identity (gap #10).
                    "speakerConfidence": cfg.speaker_confidence_default,
                    "speakerBasis": "heuristic: no diarization; VOD audio may include "
                    "co-streamers, casters, or embedded broadcast",
                    "transcriptConfidence": match.score,
                    "timestampMatched": True,
                    # Everything the editor should see before choosing. Slurs
                    # and accusations used to be silent rejections; they are
                    # surfaced here instead, because he reviews every card and
                    # asked to be given more, not fewer.
                    "verify": card.verify + review_notes,
                    "corrections": card.corrections,
                    "_editorial": proposal["editorial_score"],
                    "_rank": rank_score(
                        transcript_score=match.score,
                        editorial_score=proposal["editorial_score"],
                        speaker_confidence=cfg.speaker_confidence_default,
                        has_market=has_market,
                        quote_words=len(card.quote.split()),
                    ) * (1.0 + 0.08 * take_hits) * shelf_weight * speaker_weight(cfg, streamer),
                }
            )

    # ---- the two notes this desk kept failing, and the modules written for them ----
    # 4 October: "we should NEVER be uploading a quote with just one line of text,
    # there needs to be 3 average each time". 11 October, reading 103 cards: "i
    # still think we're missing context for a lot of these quotes".
    #
    # expand.py and context_repair.py were BUILT for exactly those two notes, with
    # his words in their docstrings, and then never called. Nothing imported
    # context_repair at all; expand was imported only for a helper. So the deck
    # went out one-line and context-free for a week while the fixes sat in the
    # tree. Everything they need — the word tokens, the speaker, whether this is
    # the streamer's own VOD — is already in scope here, and they read the same
    # card keys this function writes.
    #
    # expand first: it grows a card to three beats from the transcript alone, with
    # no model involved, so there is nothing to invent. Repair runs second and
    # only on what is still short of context, so it is asked fewer questions.
    # MEASURED AND TURNED OFF. 11 October: 85 expansion candidates across four
    # VODs (ardiis, FNS, Coach Mini, Sliggy) were judged one by one on whether
    # the appended words continue the same thought. 69 of 85 did not — padding
    # is wrong 81% of the time. A sweep of gate rules could not rescue it:
    # against a 19% base rate the best rule reached 40% precision at 25% recall,
    # so the deck would pad ten cards to gain four. The failures are not subtle
    # ("Look so", "What are you doing Take it easy bro", a mid-word splice).
    #
    # Length has to be fixed where the quote is CHOSEN, not afterwards — the
    # picker returning a span that is already three sentences, both ends
    # verified against the transcript so there is still nothing to invent.
    # Until that exists, a one-line card beats a three-line card that wanders.
    # Set VQD_EXPAND=1 to measure it again.
    if verified and words and os.environ.get("VQD_EXPAND") == "1":
        verified, grown = expand_batch(
            verified, words, streamer,
            full_transcript=full_text, source_name=source_name,
            is_own_stream=is_own_stream,
        )
        if grown:
            log.info("expand: grew %d/%d cards to %d beats", grown, len(verified), 3)
    if verified and words:
        # Repair stays on. It is model-backed and conservative — on the ardiis
        # VOD it refused 9 of 26 outright and rejected most of the rest as too
        # long, extending only 4. Refusing is the safe outcome; padding is not.
        verified, repaired = repair_batch(
            verified, words, streamer,
            full_transcript=full_text, source_name=source_name,
            is_own_stream=is_own_stream,
        )
        if repaired:
            log.info("context repair: %s", repaired)

        # Repair REPLACES the note list rather than merging into it: repair_card
        # writes compose_card's own notes plus "CONTEXT RESTORED", and everything
        # assembled above — review_flags, NAME THE SUBJECT, the unpunctuated note
        # — is dropped. collect_batches later re-adds three of them, never these,
        # so a repaired card came out of the pipeline looking like a card that was
        # fine. On George's deck of 30 October the five CONTEXT RESTORED cards were
        # the least-warned cards on it.
        #
        # Recomputed from the repaired text, not merged from the old list: the
        # notes are functions of the words that will actually ship, and repair
        # changes those words. A merge would carry a subject warning for a name
        # the repair has just pulled in.
        for card in verified:
            quote = card.get("verbatimQuote") or ""
            notes = list(card.get("verify") or [])
            fresh = review_flags(quote, card.get("tweetDraft") or "")
            again = subject_flag(quote, card.get("leadIn") or "")
            if again:
                fresh = fresh + [again]
            beatless = unpunctuated_card_note(quote, beats)
            if beatless:
                fresh = fresh + [beatless]
            asked = swallowed_question_note(
                quote, card.get("streamTitle") or "")
            if asked:
                fresh = fresh + [asked]
            card["verify"] = notes + [n for n in fresh if n not in notes]

    # The gate has to be the LAST word, not just a rail in the middle. Repair
    # rewrites verbatimQuote after every rail has run, and a 2-line card
    # reached a measured deck that way — the same shape of bug as a fix that
    # passes the tests and never reaches the image. Re-ask the only question
    # that decides whether a card ships.
    if verified:
        kept = []
        for card in verified:
            short, short_why = is_one_liner(card.get("verbatimQuote", ""))
            if short:
                _note(rejections, f"one_liner:{short_why}",
                      card.get("verbatimQuote", ""),
                      card.get("leadIn", ""), rejected_samples)
                continue
            kept.append(card)
        if len(kept) != len(verified):
            log.info("dropped %d card(s) that fell under %d lines after repair",
                     len(verified) - len(kept), MIN_LINES)
        verified = kept

    return verified, rejections


def process_vod(
    vod_url: str,
    streamer: str,
    cfg: Config,
    style: EditorialStyle | None = None,
    stream_title: str | None = None,
    priority: str = "medium",
    progress_cb=None,
    section_start: float | None = None,
    section_duration: float | None = None,
) -> PipelineResult:
    """Download, transcribe, extract, and verify one public VOD."""
    url = validate_vod_url(vod_url)
    vod_id = extract_vod_id(url)
    if not vod_id:
        raise AudioError(f"could not derive a source id from {url!r}")

    missing_tools = ensure_tools()
    if missing_tools:
        raise AudioError(f"missing required tools: {', '.join(missing_tools)}")

    style = style or EditorialStyle()
    title = stream_title or "Untitled stream"
    # A partial download starts at t=section_start in the VOD, so every chunk
    # offset must be shifted by it to stay absolute.
    base_offset = float(section_start or 0.0)

    with work_directory(cfg.work_dir) as workdir:
        if progress_cb:
            progress_cb("downloading")
        source = download_audio(
            url,
            workdir,
            timeout_seconds=cfg.download_timeout_seconds,
            section_start=section_start,
            section_duration=section_duration,
            require_cache=True,
        )
        hours = audio_hours(source)
        log.info("audio duration: %.2f hours", hours)

        chunks = split_audio(
            source,
            workdir / "chunks",
            chunk_seconds=cfg.chunk_seconds,
            overlap_seconds=cfg.chunk_overlap_seconds,
        )
        if base_offset:
            chunks = [
                Chunk(
                    index=c.index,
                    path=c.path,
                    offset_seconds=round(c.offset_seconds + base_offset, 3),
                    duration_seconds=c.duration_seconds,
                )
                for c in chunks
            ]

        if progress_cb:
            progress_cb("transcribing")
        words, segments, chunk_failures = transcribe_chunks(chunks, cfg, streamer, title)
        log.info("merged %d word tokens (%d chunk failures)", len(words), chunk_failures)

        if progress_cb:
            progress_cb("extracting")
        markets, market_as_of = fetch_valorant_markets()
        market_json = compact_market_json(markets)

        candidates, rejections = extract_candidates(
            words=words,
            streamer=streamer,
            stream_title=title,
            cfg=cfg,
            style=style,
            market_json=market_json,
            market_as_of=market_as_of,
        )
        rejected_samples = [dict(sample) for sample in LAST_REJECTED_SAMPLES]

    # Rank, dedupe, cap.
    candidates.sort(key=lambda c: c["_rank"], reverse=True)
    deduped = dedupe_matches(
        [
            {
                **c,
                "start_seconds": c["startSeconds"],
                "end_seconds": c["endSeconds"],
                "verbatim_quote": c["verbatimQuote"],
            }
            for c in candidates
        ]
    )
    dropped = len(candidates) - len(deduped)
    if dropped:
        rejections["duplicate_or_overlapping"] = rejections.get("duplicate_or_overlapping", 0) + dropped

    # Consecutive takes on one thought become one card, with the words in the
    # gap filled in from the transcript. The editor was doing this by hand:
    # "it's better to make them longer to include the full context".
    deduped, stitched = stitch_adjacent_quotes(
        deduped,
        words,
        speaker=streamer,
        full_transcript=" ".join(w.text for w in words),
    )
    if stitched:
        log.info("stitched %d take(s) into an earlier card", stitched)

    limit = min(round(cfg.max_quotes_per_vod * speaker_weight(cfg, streamer)), style_candidate_limit(style, cfg))
    final = []
    for cand in deduped[:limit]:
        cand = {k: v for k, v in cand.items() if k not in {"start_seconds", "end_seconds", "verbatim_quote"}}
        cand["vodUrl"] = url
        final.append(cand)

    result = PipelineResult(
        vod_id=vod_id,
        streamer=streamer,
        stream_title=title,
        vod_url=url,
        processed_hours=hours,
        quotes=final,
        transcript_segments=segments,
        rejections=rejections,
        rejected_samples=rejected_samples,
        chunk_failures=chunk_failures,
        words_transcribed=len(words),
    )
    result.warnings = run_warnings(result, words)
    for note in result.warnings:
        log.warning("%s: %s", streamer, note)
    return result


def default_style(cfg: Config) -> EditorialStyle:
    """House style with no dashboard configured — the local/dry-run path.

    Editorial policy still comes from config rather than dataclass defaults, so
    a dry run behaves the same as a scheduled run.
    """
    style = EditorialStyle(profanity_allowed=cfg.profanity_allowed)
    setattr(style, "candidates_per_vod", cfg.max_quotes_per_vod)
    return style


def style_candidate_limit(style: EditorialStyle, cfg: Config) -> int:
    configured = getattr(style, "candidates_per_vod", None)
    return int(configured) if configured else cfg.max_quotes_per_vod


def style_from_config(payload: dict, cfg: Config) -> EditorialStyle:
    """Build the house style from the dashboard's versioned settings."""
    editorial = payload.get("editorial") or {}
    style = EditorialStyle(
        tweet_template=editorial.get("tweetTemplate") or "",
        examples=editorial.get("examples") or [],
        rejected_examples=editorial.get("rejectedExamples") or [],
        attribution_rules=editorial.get("attributionRules") or "",
        required_terms=editorial.get("requiredTerms") or [],
        banned_terms=editorial.get("bannedTerms") or [],
        avoid_topics=editorial.get("avoidTopics") or [],
        priority_topics=editorial.get("priorityTopics") or [],
        profanity_allowed=bool(editorial.get("profanityAllowed", cfg.profanity_allowed)),
        shortening_allowed=bool(editorial.get("shorteningAllowed")),
        emoji_rules=editorial.get("emojiRules") or "",
        hashtag_rules=editorial.get("hashtagRules") or "",
        max_draft_chars=int(editorial.get("maxDraftChars") or 280),
    )
    setattr(style, "candidates_per_vod", editorial.get("candidatesPerVod") or cfg.max_quotes_per_vod)

    # Learned voice: past approve/reject verdicts override generic guidance.
    try:
        from feedback import build_style, connect

        learned = build_style(connect())
        if learned["examples"]:
            style.examples = learned["examples"] + style.examples
        if learned["rejectedExamples"]:
            style.rejected_examples = learned["rejectedExamples"]
    except Exception:
        pass  # no verdicts yet, or no local DB — proceed with configured style

    return style


def transcribe_only(
    vod_url: str,
    cfg: Config,
    out_path: str,
    stream_title: str = "",
    section_start: float | None = None,
    section_duration: float | None = None,
    streamer: str = "",
) -> dict:
    """Download and transcribe, then persist the words. No model calls.

    Transcription is the slow, expensive step; quote selection is cheap and
    worth iterating on. Splitting them means the editorial prompt can change
    without paying for the audio again.
    """
    url = validate_vod_url(vod_url)
    base_offset = float(section_start or 0.0)

    with work_directory(cfg.work_dir) as workdir:
        source = download_audio(
            url, workdir,
            timeout_seconds=cfg.download_timeout_seconds,
            section_start=section_start,
            section_duration=section_duration,
            require_cache=True,
        )
        hours = audio_hours(source)
        chunks = split_audio(
            source, workdir / "chunks",
            chunk_seconds=cfg.chunk_seconds,
            overlap_seconds=cfg.chunk_overlap_seconds,
        )
        if base_offset:
            chunks = [
                Chunk(c.index, c.path, round(c.offset_seconds + base_offset, 3), c.duration_seconds)
                for c in chunks
            ]
        words, segments, failures = transcribe_chunks(chunks, cfg, streamer, stream_title)

    payload = {
        "vodUrl": url,
        "vodId": extract_vod_id(url),
        "streamTitle": stream_title,
        "processedHours": hours,
        # What was ASKED for, so a cache can tell "we transcribed 1.1h because
        # the VOD is only 1.5h long" apart from "we transcribed 1.1h because
        # the window was small". Without this, raising the window silently
        # reuses short transcripts.
        "sectionStart": section_start or 0,
        "sectionDuration": section_duration or 0,
        "chunkFailures": failures,
        "words": [
            {"text": w.text, "start": round(w.start, 3), "end": round(w.end, 3)}
            for w in words
        ],
        "segments": segments,
    }
    # Made here as well as by the entrypoint: a missing folder at this line once discarded 33 paid
    # chunks, because the write is the last thing transcription does.
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(payload), encoding="utf-8")
    log.info("wrote %s (%d words, %d chunk failures)", out_path, len(words), failures)
    return payload


def load_transcript(path: str) -> tuple[list[Word], dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    words = [Word(w["text"], float(w["start"]), float(w["end"])) for w in data["words"]]
    return words, data


def fetch_youtube_title(url: str) -> str:
    """The video's title, for reading the speaker off a clip. "" on failure.

    Never raises: a missing title means the caller falls back to warning about
    an unattributed byline, which is recoverable. A crash here is not.
    """
    try:
        import subprocess
        done = subprocess.run(
            ["yt-dlp", "--skip-download", "--print", "%(title)s", url],
            capture_output=True, text=True, timeout=90,
        )
        return done.stdout.strip().splitlines()[0] if done.stdout.strip() else ""
    except Exception:  # noqa: BLE001 - title lookup must not kill a run
        return ""



# The dashboard is optional. When the Next.js dev server is not running — the
# normal state for days at a time — every run still burned four retries on it
# before starting real work. On a 35-second clip that is nearly half the job.
#
# A file-based breaker rather than an in-memory one: each pipeline invocation
# is a FRESH PROCESS, so a module-level flag would never survive to skip
# anything. Deliberately short-lived, so a dashboard that comes back is picked
# up within the hour rather than needing a manual reset.
_DASHBOARD_BREAKER = Path.home() / "vqd-data" / "dashboard-down"
_BREAKER_MINUTES = 60


def _dashboard_worth_trying() -> bool:
    """False while the breaker is warm from a recent failure."""
    try:
        age = time.time() - _DASHBOARD_BREAKER.stat().st_mtime
    except OSError:
        return True
    if age < _BREAKER_MINUTES * 60:
        log.debug("skipping dashboard: unreachable %.0f min ago", age / 60)
        return False
    return True


def _note_dashboard_down() -> None:
    try:
        _DASHBOARD_BREAKER.parent.mkdir(parents=True, exist_ok=True)
        _DASHBOARD_BREAKER.touch()
    except OSError:
        pass


def _note_dashboard_up() -> None:
    """Clear the breaker the moment a call succeeds."""
    try:
        _DASHBOARD_BREAKER.unlink()
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Process one public Twitch VOD.")
    parser.add_argument("vod_url", help="https://www.twitch.tv/videos/NUMERIC_ID")
    parser.add_argument("--streamer", required=True, help="Twitch login")
    parser.add_argument("--dry-run", action="store_true", help="do not post to the dashboard")
    parser.add_argument("--output", help="write the result JSON here")
    parser.add_argument("--title", help="override the stream title")
    parser.add_argument("--run-id", help="quote-selection budget scope")
    parser.add_argument(
        "--section-start",
        type=float,
        help="only process from this VOD second (audit/testing)",
    )
    parser.add_argument(
        "--section-duration",
        type=float,
        help="how many seconds to process from --section-start",
    )
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument(
        "--save-transcript",
        help="transcribe only, write the transcript here, and stop",
    )
    parser.add_argument(
        "--from-transcript",
        help="skip download/transcription and extract from this saved transcript",
    )
    args = parser.parse_args()
    selection_run_id = args.run_id or (
        f"{datetime.now(timezone.utc).date().isoformat()}:"
        f"{args.streamer.lower()}:{extract_vod_id(args.vod_url) or 'unknown'}")
    set_run_id(selection_run_id)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Third-party debug logs print full request URLs (and anything in them).
    # Keep them at WARNING even under --verbose so credentials cannot leak.
    for noisy in ("urllib3", "httpx", "httpcore", "openai", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # A YouTube clip is titled after whoever is talking — "FNS On MIBR ...",
    # "LEV spike: ...". Running one with --streamer youtube produced ten cards
    # bylined "🎙️ youtube on ..." with a credit reading "[youtube Stream]".
    # Read the real speaker off the title instead; the rules credit the
    # streamer, never the re-uploader.
    if args.streamer.lower() in ("youtube", "yt", "clip"):
        from clip_speaker import speaker_from_title
        probe = args.title or fetch_youtube_title(args.vod_url)
        who = speaker_from_title(probe or "")
        if who:
            log.info("clip speaker read from title: %s", who)
            args.streamer = who
        else:
            log.warning(
                "could not read a speaker from %r — the card would be bylined "
                "%r. Pass --streamer explicitly.", probe, args.streamer)

    cfg = load_config()
    missing = cfg.missing_for_processing()
    if missing and not args.dry_run:
        log.error("missing configuration: %s", ", ".join(missing))
        return 2

    title = args.title
    style: EditorialStyle | None = None
    x_handle = None

    # Prefer the real Twitch title over any generic label (gap #9).
    #
    # Only for TWITCH VODs. extract_vod_id returns "yt:J-rva1EYgBE" for a
    # YouTube URL, which was handed to Twitch's video API and correctly
    # refused with HTTP 400 — a guaranteed-to-fail round trip on every clip.
    # With the clip channels feeding the desk this runs constantly, and on a
    # 35-second job it was 16 seconds of pure waste alongside the dashboard
    # call below.
    vod_id = extract_vod_id(args.vod_url)
    is_youtube = str(vod_id).startswith("yt:")
    if (cfg.twitch_client_id and cfg.twitch_client_secret
            and not title and vod_id and not is_youtube):
        try:
            client = TwitchClient(cfg.twitch_client_id, cfg.twitch_client_secret)
            video = client.get_video(vod_id)
            if video:
                title = video.title
                log.info("twitch title: %s", title)
            else:
                log.warning("VOD is not publicly viewable; refusing to process")
                return 3
        except TwitchError as exc:
            log.warning("could not fetch Twitch metadata: %s", exc)

    if cfg.ingest_secret and _dashboard_worth_trying():
        try:
            client_dash = DashboardClient(cfg.dashboard_base_url, cfg.ingest_secret)
            payload = client_dash.fetch_worker_config()
            style = style_from_config(payload, cfg)
            for s in payload.get("streamers", []):
                if s.get("twitchLogin", "").lower() == args.streamer.lower():
                    x_handle = s.get("xHandle")
            _note_dashboard_up()
        except DashboardError as exc:
            log.warning("could not load dashboard config: %s", exc)
            _note_dashboard_down()

    try:
        if args.save_transcript:
            transcribe_only(
                args.vod_url, cfg, args.save_transcript,
                stream_title=title or "",
                section_start=args.section_start,
                section_duration=args.section_duration,
                # Non-English streamers need multilingual weights; without
                # this the language choice silently reverts to the default.
                streamer=args.streamer.lower(),
            )
            return 0

        if args.from_transcript:
            words, saved = load_transcript(args.from_transcript)
            log.info("loaded %d words from %s", len(words), args.from_transcript)
            markets, market_as_of = fetch_valorant_markets()
            handle = args.streamer
            candidates, rejections = extract_candidates(
                words=words,
                streamer=args.streamer.lower(),
                stream_title=title or saved.get("streamTitle", ""),
                cfg=cfg,
                style=style or default_style(cfg),
                market_json=compact_market_json(markets),
                market_as_of=market_as_of,
                streamer_handle=handle,
                is_own_stream=True,
            )
            candidates.sort(key=lambda c: c["_rank"], reverse=True)
            deduped = dedupe_matches([
                {**c, "start_seconds": c["startSeconds"], "end_seconds": c["endSeconds"],
                 "verbatim_quote": c["verbatimQuote"]}
                for c in candidates
            ])
            # Same join as the live path, so --from-transcript reproduces what a
            # scheduled run would have shipped.
            deduped, stitched = stitch_adjacent_quotes(
                deduped,
                words,
                speaker=args.streamer.lower(),
                full_transcript=" ".join(w.text for w in words),
            )
            if stitched:
                log.info("stitched %d take(s) into an earlier card", stitched)
            final = []
            for cand in deduped[: round(cfg.max_quotes_per_vod * speaker_weight(cfg, args.streamer))]:
                cand = {k: v for k, v in cand.items()
                        if k not in {"start_seconds", "end_seconds", "verbatim_quote"}}
                cand["vodUrl"] = saved.get("vodUrl", args.vod_url)
                final.append(cand)
            # The saved transcript's `words` are already merged, so the audit
            # must verify against THOSE, not the raw per-chunk segments — those
            # still contain the overlap region twice.
            merged_segment = [{
                "segmentIndex": 0,
                "startSeconds": words[0].start if words else 0.0,
                "endSeconds": words[-1].end if words else 0.0,
                "text": " ".join(w.text for w in words),
                "words": [
                    {"text": w.text, "start": round(w.start, 3), "end": round(w.end, 3)}
                    for w in words
                ],
            }] if words else []
            result = PipelineResult(
                vod_id=saved.get("vodId") or extract_vod_id(args.vod_url) or "0",
                streamer=args.streamer.lower(),
                stream_title=title or saved.get("streamTitle", ""),
                vod_url=saved.get("vodUrl", args.vod_url),
                processed_hours=float(saved.get("processedHours", 0)),
                quotes=final,
                transcript_segments=merged_segment,
                rejections=rejections,
                rejected_samples=[
                    dict(sample) for sample in LAST_REJECTED_SAMPLES
                ],
                words_transcribed=len(words),
            )
            result.warnings = run_warnings(result, words)
            for note in result.warnings:
                log.warning("%s: %s", result.streamer, note)
        else:
            result = process_vod(
                args.vod_url,
                args.streamer.lower(),
                cfg,
                style=style,
                stream_title=title,
                section_start=args.section_start,
                section_duration=args.section_duration,
            )
    except (AudioError, TranscriptionError) as exc:
        log.error("pipeline failed: %s", exc)
        return 1

    print(json.dumps(
        {
            "vodId": result.vod_id,
            "streamer": result.streamer,
            "streamTitle": result.stream_title,
            "processedHours": result.processed_hours,
            "wordsTranscribed": result.words_transcribed,
            "chunkFailures": result.chunk_failures,
            "rejections": result.rejections,
            # The rejected quotes themselves. The counts alone cannot
            # tell you whether a gate is right.
            "rejectedSamples": result.rejected_samples,
            # A zero-card VOD, or a transcript with no beats in it, must not
            # read as "he said nothing worth quoting".
            "warnings": result.warnings,
            "quoteCount": len(result.quotes),
            "quotes": result.quotes,
        },
        indent=2,
    ))

    if args.output:
        Path(args.output).write_text(
            json.dumps(asdict(result), indent=2), encoding="utf-8"
        )
        log.info("wrote %s", args.output)

    if args.dry_run:
        log.info("dry run: nothing was sent to the dashboard")
        return 0

    try:
        client_dash = DashboardClient(cfg.dashboard_base_url, cfg.ingest_secret)
        client_dash.save_transcript(result.vod_id, result.transcript_segments)
        inserted = client_dash.ingest(result.payload(x_handle, None))
        log.info("dashboard accepted %d new candidates", inserted)
    except DashboardError as exc:
        log.error("ingest failed: %s", exc)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
