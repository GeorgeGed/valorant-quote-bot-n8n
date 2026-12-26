#!/usr/bin/env python3
"""Independently verify every quote in a pipeline result against the transcript.

    python worker/audit.py /tmp/result.json

This is the check that must pass before anything is posted. It does not trust
the pipeline's own bookkeeping: it re-derives each quote from the stored word
tokens and compares, word for word.

It exists because it caught a real bug — a verbatim quote displayed as
"I did say 6 half" when the transcript actually said "I did say 6 .6 half".
Run it after every dry run on a new VOD.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path


def write_report(path: Path, payload: dict) -> None:
    """Publish a completed machine-readable report atomically."""
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def transcript_manifest_sha256(payloads: list[bytes]) -> str:
    """Digest the ordered immutable transcript byte snapshots."""
    hashes = [hashlib.sha256(payload).hexdigest() for payload in payloads]
    encoded = json.dumps(hashes, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}h{(s % 3600) // 60:02d}m{s % 60:02d}s"


def normalize(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]", "", text.lower()).split()


# Filler and stutters may legitimately be removed from a quote (RULES_ANNOTATED
# 2.3): they carry no meaning. The auditor must therefore compare on meaningful
# words only, or every correctly-trimmed quote reads as a mismatch.
#
# This list is deliberately SHORT and must MIRROR editorial.FILLER exactly.
# Every word added here is a word the auditor can no longer see going missing,
# so pronouns, stance markers, and content words stay out of it.
FILLER_WORDS = {
    "uh", "um", "er", "ah", "erm", "hmm", "mm",
}
# Discourse phrases the composer strips, mirroring editorial.FILLER_PHRASES.
# These are matched as PHRASES, not single words, so "you know" going missing
# is expected while a lone "know" disappearing is still caught.
FILLER_PHRASES = [
    ("i", "mean"), ("you", "know"), ("kind", "of"),
    ("sort", "of"), ("like", "i", "said"),
]


def drop_filler_phrases(tokens: list[str]) -> list[str]:
    """Remove the exact discourse phrases the composer is allowed to strip."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        matched = 0
        for phrase in FILLER_PHRASES:
            n = len(phrase)
            if tuple(tokens[i : i + n]) == phrase:
                matched = n
                break
        if matched:
            i += matched
            continue
        out.append(tokens[i])
        i += 1
    return out


def meaningful(text: str) -> list[str]:
    """Comparison tokens with only narrowly allowed filler removed.

    Tokens keep their raw form apart from case and punctuation stripping, so
    "6" and ".6" remain distinguishable — collapsing them is what let a dropped
    word through undetected.

    Hyphen spacing is normalised ("two -o" == "two-o") because that is
    presentation, not wording. Flag emoji are dropped: a verified flag is an
    annotation the card adds beside a team name, not a change to the words.
    """
    lowered = text.lower()
    # Drop regional-indicator characters (flag emoji) and close the gap they
    # leave behind. "BBL 🇹🇷." must become "bbl." not "bbl ." — otherwise the
    # orphaned period reads as an extra token the transcript does not have.
    lowered = re.sub(r"\s*[\U0001F1E6-\U0001F1FF]+\s*", " ", lowered)
    lowered = re.sub(r"\s+([,.!?;:])", r"\1", lowered)
    # The same gap, before a possessive clitic. "Oxy 🇺🇸's profile" must become
    # "oxy's profile" and not "oxy 's profile", which splits one transcript
    # token into two and fails nothing_dropped — the card is then discarded for
    # a flag the card itself added. The team annotator has emitted this shape
    # in lead-ins since it shipped ("KC 🇫🇷's turnaround"); no body had ever
    # carried one, so nothing exercised it until players were flagged too.
    # Nobody writes "Oxy 's", so a space before the clitic is always this gap.
    lowered = re.sub(r"\s+(?=['’]s\b)", "", lowered)
    # Close hyphen gaps so spacing differences are not read as word changes.
    lowered = re.sub(r"\s*-\s*", "-", lowered)
    # Sentence-final punctuation is presentation: "year." and "year" are the
    # same word. A LEADING dot is not — ".6" and "6" are different tokens, and
    # conflating them is exactly the corruption this auditor exists to catch.
    lowered = re.sub(r"(?<=[a-z0-9])[.,!?;:]+(?=\s|$)", "", lowered)
    words = re.sub(r"[^a-z0-9'.\- ]", "", lowered).split()
    out: list[str] = []
    for word in words:
        bare = word.strip(".")
        if bare in FILLER_WORDS:
            continue
        # Real speech repeats words for emphasis — "year after year after
        # year", "I want to want to watch it" — so repetition is evidence,
        # not filler. Chunk overlap is already removed by
        # matching.merge_overlapping_words before this independent audit.
        #
        # The token keeps its punctuation: "6" and ".6" MUST stay distinct, or
        # the dropped-word corruption this auditor exists to catch walks
        # straight through.
        out.append(word)
    return drop_filler_phrases(out)


def is_subsequence(needle: list[str], haystack: list[str]) -> bool:
    """True when every needle token appears in haystack, in order."""
    it = iter(haystack)
    return all(token in it for token in needle)


def correction_pair(note: object) -> tuple[str, str] | None:
    """Parse one declared repair without trusting it as evidence."""
    if not isinstance(note, str) or note.count("→") != 1:
        return None
    wrong, right = (part.strip() for part in note.split("→", 1))
    right = right.split("(", 1)[0].strip()
    if not wrong or not right:
        return None
    return wrong.casefold(), right.casefold()


def trusted_quote_repairs(
    raw_quote: str,
    full_transcript: str,
    lead_in: str,
) -> tuple[str, set[tuple[str, str]], set[tuple[str, str]]]:
    """Replay only deterministic, code-owned editorial repairs.

    The card's ``corrections`` field is untrusted input.  It may document a
    repair, but it cannot authorize one.  The auditor independently runs the
    same narrow vocabulary/name/notation rules against authenticated words and
    then checks that the card declared every quote-body repair and no invented
    repair.
    """
    from editorial import (
        apply_lexicon,
        normalize_lead_in,
        normalize_scorelines,
        repair_homophones,
        repair_player_names,
        repair_spoken_forms,
        repair_team_names,
        repair_vocabulary,
    )
    from substance import repair_quote_words

    body = raw_quote
    body_notes: list[str] = []
    body, notes = apply_lexicon(body, full_transcript)
    body_notes.extend(notes)
    body, notes = repair_team_names(body, full_transcript)
    body_notes.extend(notes)
    body, notes = repair_player_names(body, full_transcript)
    body_notes.extend(notes)
    body, notes = repair_vocabulary(body)
    body_notes.extend(notes)
    body, notes = repair_homophones(body)
    body_notes.extend(notes)
    body, notes = repair_quote_words(body, full_transcript)
    body_notes.extend(notes)
    body, notes = normalize_scorelines(body)
    body_notes.extend(notes)
    # "Luxio" is lukxo, whatever the card is about; "Cain" is keiko's team-mate only beside a word that
    # says so (spoken_forms). The composer runs the rule and reports it as a note to check, not as a
    # correction. The auditor did not run it, so every quote that named a player this way was refused.
    body, _ = repair_spoken_forms(body, lead_in)

    lead = normalize_lead_in(lead_in)
    lead, lead_team_notes = repair_team_names(lead)
    _, lead_player_notes = repair_player_names(lead, full_transcript)

    body_pairs = {
        pair for pair in (correction_pair(note) for note in body_notes)
        if pair is not None
    }
    all_pairs = body_pairs | {
        pair for pair in (
            correction_pair(note)
            for note in [*lead_team_notes, *lead_player_notes]
        )
        if pair is not None
    }
    return body, body_pairs, all_pairs


def repaired_in_lead(pair: tuple[str, str], lead_in: str, full_transcript: str) -> bool:
    """A declared repair the code made on the lead-in. The card stores its lead-in already repaired, so the
    rule finds nothing left to do there; it is run on the word as it was."""
    from editorial import repair_player_names, repair_team_names

    wrong, right = pair
    if right not in lead_in.casefold():
        return False
    notes = [*repair_team_names(wrong)[1], *repair_player_names(wrong, full_transcript)[1]]
    return pair in {correction_pair(note) for note in notes}


def joined_digits(text: str) -> str:
    """Scores and decimals as one token, however either side spaced them: "13 .15ed", "13 5"."""
    return re.sub(r"(?<=\d)\s+(?=[.\d])", "", text)


def spoken_spans(span: list[dict], end: float) -> list[list[dict]]:
    """The words of the card's seconds, then the same without the words that begin as the quote ends.

    After a pause the transcriber gives a run of words no length at all and stamps each with the instant
    the last one ended: "...go to the." ends at 35755.20 and the next line's "Yeah," is 35755.20 to
    35755.20. They fall inside the card's seconds, and the auditor called the quote cut short. The quote's
    own last words can be stamped the same way, so each shorter ending is tried in turn. A word with a
    length of its own is always the quote's, so one dropped from the end is still caught.
    """
    own = [w for w in span if w["start"] < end - 0.01]
    after = span[len(own):] if span[:len(own)] == own else []
    return [span, *(own + after[:n] for n in range(len(after) - 1, -1, -1))]


def repairs_still_owed(shown: str) -> tuple[str, set[tuple[str, str]]]:
    """The card's quote with today's name rules run on it, and the repairs they made.

    A card is audited by the rules of the day it reaches a deck, and it may have been cut the day before a
    rule was written: "L0ud" (26 Dec 2026) is what the transcriber wrote and what the card says, and the new
    rule makes LOUD of the transcript only. That card is not a changed quote, and refusing it cost the deck
    the card, or a top-up its whole build. The same rules run on the card must make the very same repair;
    board/refresh.repair_names puts the word right on the desk. Nothing is owed on a card cut since.
    """
    from editorial import repair_homophones, repair_team_names, repair_vocabulary

    out = shown
    notes: list[str] = []
    for repair in (repair_team_names, repair_vocabulary, repair_homophones):
        out, made = repair(out)
        notes.extend(made)
    return out, {pair for pair in (correction_pair(note) for note in notes) if pair is not None}


def draft_parts(draft: str) -> tuple[str, str, list[str]] | None:
    """Parse the canonical header, quoted body, and optional suffix blocks."""
    marker = '\n\n"'
    marker_at = draft.find(marker)
    if marker_at < 0:
        return None
    header = draft[:marker_at]
    if not header or "\n" in header or "\r" in header:
        return None
    start = marker_at + len(marker)
    # The quote itself may contain paragraph breaks. Its outer closing mark is
    # the final quote followed by the closer/credit separator or end-of-post.
    for index in range(len(draft) - 1, start - 1, -1):
        if draft[index] != '"':
            continue
        if index + 1 == len(draft):
            return header, draft[start:index], []
        if draft.startswith("\n\n", index + 1):
            suffix = draft[index + 3:]
            blocks = suffix.split("\n\n") if suffix else []
            if not blocks or any(not block for block in blocks):
                return None
            return header, draft[start:index], blocks
    return None


def draft_quote_body(draft: str) -> str | None:
    """Extract the speaker's quoted body from the finished post text."""
    parsed = draft_parts(draft)
    return None if parsed is None else parsed[1]


def expected_byline(data: dict, quote: dict) -> str:
    """Resolve the Twitch/X identity with the same deterministic roster rules."""
    from editorial import display_handle, find_person
    from image_roster import canonical_handle

    raw = str(
        quote.get("_streamer")
        or data.get("xHandle")
        or data.get("streamer")
        or ""
    ).lstrip("@").strip()
    canonical = canonical_handle(raw)
    data_streamer = canonical_handle(str(data.get("streamer") or ""))
    person = (
        find_person(raw)
        or find_person(canonical)
        or find_person(data_streamer)
    )
    if person is not None:
        display = display_handle(person.handle)
        flag = person.flag if person.flag_verified and person.flag else ""
    else:
        display = display_handle(canonical)
        flag = ""
    return f"{display}{f' {flag}' if flag else ''}"


def draft_structure_ok(draft: str, data: dict, quote: dict) -> bool:
    """Verify every non-quote byte is a derived header, closer, or credit."""
    parsed = draft_parts(draft)
    if parsed is None:
        return False
    header, _, suffixes = parsed
    lead = (quote.get("leadIn") or "").strip()
    if not lead or header != f"🎙️ {expected_byline(data, quote)} on {lead}:":
        return False

    closer = (quote.get("closer") or "").strip()
    remaining = list(suffixes)
    if closer:
        if not remaining or remaining.pop(0) != closer:
            return False

    if "sourceCredit" in quote or "streamCredit" in quote:
        expected_credits: list[str] = []
        source_credit = str(quote.get("sourceCredit") or "").strip()
        if source_credit:
            expected_credits.append(f"[{source_credit}]")
        stream_credit = str(quote.get("streamCredit") or "").strip()
        if stream_credit:
            expected_credits.append(stream_credit)
        return remaining == expected_credits

    # Legacy source batches did not retain their credit components. They may
    # be ingested, but the enriched posting artifact always carries explicit
    # fields and is checked by the exact branch above.
    if len(remaining) > 2:
        return False
    return all(
        re.fullmatch(r"\[[^\[\]\r\n]{1,160}\]", block) is not None
        for block in remaining
    )


def published_quote(text: str) -> str:
    """Normalise layout whitespace only; every published character stays exact."""
    return " ".join(text.split())


def posting_digest(verbatim_quote: str, tweet_draft: str) -> str:
    """Bind the exact audited quote pair across collection and enrichment."""
    body = draft_quote_body(tweet_draft)
    if body is None:
        return ""
    payload = json.dumps(
        [verbatim_quote, body], ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("result", help="JSON written by pipeline.py --output")
    parser.add_argument("--context-words", type=int, default=14)
    parser.add_argument("--transcripts", nargs="*", default=[],
                        help="transcript files to verify against, for a MERGED "
                             "batch that has no embedded segments")
    parser.add_argument(
        "--report-json",
        help="atomically write the completed per-quote audit protocol here",
    )
    args = parser.parse_args()

    result_bytes = Path(args.result).read_bytes()
    input_sha256 = hashlib.sha256(result_bytes).hexdigest()
    data = json.loads(result_bytes)
    quotes = data.get("quotes", [])
    segments = data.get("transcript_segments", [])

    # Explicit transcript snapshots are an independent evidence boundary. Once
    # supplied, never fall back to transcript words embedded beside the card:
    # a caller could otherwise rewrite both the claim and its alleged proof.
    words: list[dict] = []
    if not args.transcripts:
        for segment in segments:
            words.extend(segment.get("words", []))

    # A merged batch carries quotes from several VODs and no embedded
    # transcript, so every quote fails with "no transcript words found" — which
    # reads exactly like fabrication and is not. Load the transcripts and index
    # them per VOD so each quote is checked against its OWN source.
    by_vod: dict[str, list[dict]] = {}
    transcript_payloads: list[bytes] = []
    for path in args.transcripts:
        try:
            transcript_bytes = Path(path).read_bytes()
            transcript_payloads.append(transcript_bytes)
            payload = json.loads(transcript_bytes)
        except (OSError, ValueError) as exc:
            print(f"cannot read transcript {path}: {exc}", file=sys.stderr)
            return 2
        source_quotes = payload.get("quotes") or []
        vod = (
            payload.get("vodUrl")
            or payload.get("vod_url")
            or (source_quotes[0].get("vodUrl", "") if source_quotes else "")
        )
        found = payload.get("words") or []
        if not found:
            for segment in payload.get("segments", []):
                found.extend(segment.get("words", []))
        if not found:
            for segment in payload.get("transcript_segments", []):
                found.extend(segment.get("words", []))
        # Transcripts write 'text'; the audit path expects 'word'.
        normalised = [
            {
                **w,
                "text": w.get("text", w.get("word", "")),
                "word": w.get("word", w.get("text", "")),
            }
            for w in found
        ]
        by_vod.setdefault(vod, []).extend(normalised)
        print(f"loaded {len(normalised)} words for {vod or path}")

    if args.transcripts:
        # Deliberately NOT flattened into one list: two VODs both start at
        # t=0, so a merged timeline lets a quote "verify" against a different
        # streamer's audio at the same offset. Each quote is checked against
        # the transcript of its own vodUrl, and a quote whose transcript is
        # missing fails rather than falling back to someone else's words.
        for vod, group in by_vod.items():
            group.sort(key=lambda w: (w["start"], w["end"]))
            deduplicated: list[dict] = []
            seen_words: set[tuple[float, float, str]] = set()
            for word in group:
                identity = (
                    float(word["start"]),
                    float(word["end"]),
                    str(word.get("text") or ""),
                )
                if identity in seen_words:
                    continue
                seen_words.add(identity)
                deduplicated.append(word)
            by_vod[vod] = deduplicated
        words = []
    else:
        words.sort(key=lambda w: w["start"])

    print(f"VOD {data.get('vod_id')} — {data.get('streamer')}")
    print(f"title: {data.get('stream_title')}")
    print(f"{len(words)} transcript words spanning "
          f"{words[0]['start']:.1f}s → {words[-1]['end']:.1f}s" if words else "no words")
    print(f"{len(quotes)} accepted quote(s)")
    print("=" * 96)

    failures = 0
    results: list[dict] = []

    for i, quote in enumerate(quotes, 1):
        start = quote["startSeconds"]
        end = quote["endSeconds"]
        # Per-VOD when transcripts were supplied for a merged batch, so a
        # quote is only ever checked against its own stream.
        source = (
            by_vod.get(quote.get("vodUrl", ""), [])
            if args.transcripts else words
        )
        span = [w for w in source if w["start"] >= start - 0.01 and w["end"] <= end + 0.01]
        shown = quote["verbatimQuote"]

        # Two things must hold:
        #  1. Every meaningful card word appears in the span, in order.
        #  2. Nothing meaningful was DROPPED from the middle of the span, which
        #     is the corruption that shipped a quote reading "I did say 6 half"
        #     when the transcript said "I did say 6 .6 half".
        # Filler removal is legitimate; losing a content word is not.
        #
        # Card-declared corrections document repairs but never authorize them.
        # Replay only deterministic, code-owned repair rules against the
        # authenticated transcript, then verify the declaration itself.
        full_transcript = " ".join(w["text"] for w in source)
        lead_in = str(quote.get("leadIn") or "")
        owed_text, owed = repairs_still_owed(shown)
        for words_said in spoken_spans(span, end):
            reconstructed = " ".join(w["text"] for w in words_said)
            repaired, required_body_repairs, trusted_repairs = trusted_quote_repairs(
                reconstructed, full_transcript, lead_in)
            card_tokens = meaningful(joined_digits(
                owed_text if owed & required_body_repairs else shown))
            # Scoreline notation is deterministic, but the transcript may space a
            # decimal differently ("13 .15ed"). Normalise the same way the composer
            # does so notation is not read as rewording. Both sides, or a card that
            # says "13 5" as the transcript does is refused for saying "135".
            span_tokens = meaningful(joined_digits(repaired))
            if card_tokens == span_tokens:
                span = words_said
                break
        else:
            # Nothing fitted: report against everything said in the card's seconds.
            reconstructed = " ".join(w["text"] for w in span)
            repaired, required_body_repairs, trusted_repairs = trusted_quote_repairs(
                reconstructed, full_transcript, lead_in)
            card_tokens = meaningful(joined_digits(
                owed_text if owed & required_body_repairs else shown))
            span_tokens = meaningful(joined_digits(repaired))
        declared = quote.get("corrections", []) or []
        declared_pairs = (
            [correction_pair(note) for note in declared]
            if isinstance(declared, list) else [None]
        )
        corrections_ok = (
            all(pair is not None for pair in declared_pairs)
            and required_body_repairs.issubset(set(declared_pairs) | owed)
            and all(pair in trusted_repairs or repaired_in_lead(pair, lead_in, full_transcript)
                    for pair in declared_pairs)
        )
        in_order = bool(card_tokens) and is_subsequence(card_tokens, span_tokens)
        nothing_dropped = card_tokens == span_tokens
        exact = in_order and nothing_dropped
        in_range = bool(span)
        ordered = end > start
        # The card is the post. rules.md sets the ceiling at the X Premium
        # limit; 280 only applies to a free account.
        max_chars = int(os.environ.get("MAX_CARD_CHARS", "4000"))
        length_ok = len(quote["tweetDraft"]) <= max_chars
        draft_body = draft_quote_body(quote["tweetDraft"])
        draft_exact = (
            draft_body is not None
            and published_quote(draft_body) == published_quote(shown)
        )
        draft_structured = draft_structure_ok(quote["tweetDraft"], data, quote)
        expected_posting_digest = str(quote.get("_auditedPostingDigest") or "")
        actual_posting_digest = posting_digest(shown, quote["tweetDraft"])
        digest_required = bool(quote.get("_batch"))
        posting_digest_ok = (
            (not digest_required and not expected_posting_digest)
            or (
                bool(expected_posting_digest)
                and expected_posting_digest == actual_posting_digest
            )
        )
        confident = quote["transcriptConfidence"] >= 0.86

        # The closer is the ACCOUNT's voice, not the speaker's. It is not
        # verifiable against the transcript, so it is held to its own rule:
        # it may ask or muse, but it may never assert news.
        closer = quote.get("closer", "") or ""
        closer_ok = True
        if closer:
            if len(closer.split()) > 14:
                closer_ok = False
            if re.search(
                r"\b(?:confirmed|announced|reportedly|sources say|has signed|will sign)\b",
                closer,
                re.I,
            ):
                closer_ok = False

        ok = (exact and in_range and ordered and length_ok and draft_exact
              and draft_structured
              and posting_digest_ok and corrections_ok and confident and closer_ok)
        if not ok:
            failures += 1
        results.append({"index": i, "passed": ok})

        print(f"\n[{i}] {clock(start)} → {clock(end)}   "
              f"match={quote['transcriptConfidence']}  {'PASS' if ok else '*** FAIL ***'}")
        print(f"    shown        : \"{shown}\"")
        if not exact:
            print(f"    transcript   : \"{reconstructed}\"")
            print("    ^^ MISMATCH: the displayed quote is not the transcript's words")
        print(f"    draft        : {quote['tweetDraft'][:120]}"
              f"{'…' if len(quote['tweetDraft']) > 120 else ''} ({len(quote['tweetDraft'])} chars)")
        print(f"    speaker conf : {quote['speakerConfidence']} — {quote.get('speakerBasis', 'n/a')}")

        if span:
            first = next((j for j, w in enumerate(source)
                          if w["start"] == span[0]["start"]), None)
            if first is not None:
                n = args.context_words
                before = " ".join(
                    w["text"] for w in source[max(0, first - n):first])
                after = " ".join(
                    w["text"] for w in
                    source[first + len(span):first + len(span) + n])
                print(f"    before       : …{before}")
                print(f"    after        : {after}…")

        link = quote["vodUrl"].split("?")[0] + f"?t={clock(max(0, start - 2))}"
        print(f"    verify here  : {link}")

        if not length_ok:
            print(f"    *** draft exceeds {max_chars} characters")
        if not draft_exact:
            print("    *** draft quote differs from verified verbatimQuote")
        if not draft_structured:
            print("    ^^ MISMATCH: draft structure differs from audited card fields")
        if not posting_digest_ok:
            print("    ^^ MISMATCH: posting digest differs from audited source card")
        if not corrections_ok:
            print("    ^^ MISMATCH: declared correction was not produced by trusted repair rules")
        if not closer_ok:
            print(f"    *** closer breaks house rule: {closer!r}")
        if not confident:
            print("    *** transcript confidence below 0.86")
        if not ordered:
            print("    *** end is not after start")
        if not in_range:
            print("    *** no transcript words found in this span")

    if args.report_json:
        write_report(Path(args.report_json), {
            "version": 1,
            "inputSha256": input_sha256,
            "transcriptManifestSha256": transcript_manifest_sha256(
                transcript_payloads),
            "quoteCount": len(quotes),
            "checked": len(results),
            "failureCount": failures,
            "results": results,
        })

    print("\n" + "=" * 96)
    print(
        f"\nAUDIT_COMPLETE checked={len(quotes)} failures={failures}",
        flush=True,
    )
    if failures:
        print(f"{failures} of {len(quotes)} quote(s) FAILED verification. Do not post these.")
        return 1
    print(f"All {len(quotes)} quote(s) verified word-for-word against the transcript.")
    print("Listen at each link before posting: transcription is good, not perfect.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
