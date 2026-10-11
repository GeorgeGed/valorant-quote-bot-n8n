"""Recompose an old batch's cards with the current editorial code.

The quotes are already selected and already verified word-for-word; what is
stale is the formatting — a batch cut before the roster supplement ships
without the speaker's flag, and before the repair tables ships with mangled
names. Recomposing costs nothing (no model call) and changes only how the
card is assembled from words the speaker really said.

The auditor still has to pass it afterwards, exactly as for a fresh batch.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import editorial as ed  # noqa: E402


def main() -> int:
    if len(sys.argv) < 4:
        print("usage: recompose.py <batch.json> <transcript.json> <out.json>")
        return 2

    batch_path, transcript_path, out_path = (Path(p) for p in sys.argv[1:4])
    batch = json.loads(batch_path.read_text(encoding="utf-8"))
    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
    full = " ".join(w["text"] for w in transcript.get("words", []))

    speaker = batch.get("streamer", "")
    changed = 0
    skipped: list[str] = []

    for quote in batch.get("quotes", []):
        # Recompose only cards whose stored quote is still the transcript's own
        # words. A batch that already had repairs applied stores the repaired
        # text, so replaying the original correction against it finds nothing
        # and the auditor — correctly — calls the card a mismatch. Those cards
        # keep the draft they were verified with.
        stored = quote.get("verbatimQuote", "")
        if quote.get("corrections") and stored and stored.lower() not in full.lower():
            skipped.append(stored[:40])
            continue

        card = ed.compose_card(
            speaker=speaker,
            lead_in=quote.get("leadIn", ""),
            quote=quote.get("verbatimQuote", ""),
            full_transcript=full,
        )
        if card.text != quote.get("tweetDraft"):
            changed += 1
        quote["tweetDraft"] = card.text
        quote["verify"] = card.verify
        # Corrections accumulate; they are not replaced. The auditor replays
        # every declared correction against the original transcript words, so
        # dropping an earlier repair (zekin → zekken) makes an honest card look
        # like a fabrication. Recomposition can only ever add to this history.
        previous = list(quote.get("corrections") or [])
        for fix in card.corrections:
            if fix not in previous:
                previous.append(fix)
        quote["corrections"] = previous

    out_path.write_text(json.dumps(batch, indent=2), encoding="utf-8")
    print(f"recomposed {changed}/{len(batch.get('quotes', []))} cards -> {out_path}")
    if skipped:
        print(f"  left {len(skipped)} already-repaired card(s) as verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
