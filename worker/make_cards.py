#!/usr/bin/env python3
"""Turn verified pipeline quotes into house-format cards.

    python worker/make_cards.py /tmp/vqd-e2e2.json --streamer FNS --own-stream

The model supplies only a quote and a lead-in. Everything visible on the card —
speaker, flag, casing, beats, credit, blocks — is assembled here, in code.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from editorial import compose_card  # noqa: E402


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}h{(s % 3600) // 60:02d}m{s % 60:02d}s"


def lead_in_from_draft(draft: str) -> str:
    """Recover a lead-in from an older free-form draft.

    Transitional only: drafts produced before the editorial layer contain their
    own header line. New runs get the lead-in from the model directly.
    """
    first = draft.split("\n", 1)[0].strip().rstrip(":")
    for prefix in ("FNS on ", "FNS ", "on "):
        if first.lower().startswith(prefix.lower()):
            first = first[len(prefix):]
            break
    return first.strip() or "the match"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("result", help="pipeline JSON")
    parser.add_argument("--streamer", required=True, help="speaker handle, e.g. FNS")
    parser.add_argument("--own-stream", action="store_true",
                        help="source is the speaker's own broadcast (no credit)")
    parser.add_argument("--source", default="", help="outlet or channel name")
    args = parser.parse_args()

    data = json.loads(Path(args.result).read_text(encoding="utf-8"))
    transcript = " ".join(
        w["text"]
        for seg in data.get("transcript_segments", [])
        for w in seg.get("words", [])
    )

    cards = []
    for quote in data.get("quotes", []):
        card = compose_card(
            speaker=args.streamer,
            lead_in=lead_in_from_draft(quote.get("tweetDraft", "")),
            quote=quote["verbatimQuote"],
            source_name=args.source,
            is_own_stream=args.own_stream,
            full_transcript=transcript,
        )
        cards.append((quote, card))

    for i, (quote, card) in enumerate(cards, 1):
        start = quote["startSeconds"]
        link = quote["vodUrl"].split("?")[0] + f"?t={clock(max(0, start - 2))}"
        state = "POSTABLE" if card.postable else f"BLOCKED ({', '.join(card.blocks)})"
        print(f"\n{'=' * 78}\n[{i}] {state}   match={quote['transcriptConfidence']}   {link}\n")
        print(card.text)
        if card.corrections:
            print(f"\n  corrections: {'; '.join(card.corrections)}")
        if card.verify:
            for v in card.verify:
                print(f"  VERIFY: {v}")
        print(f"  chars: {len(card.text)}")

    postable = sum(1 for _, c in cards if c.postable)
    print(f"\n{'=' * 78}\n{postable} of {len(cards)} postable.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
