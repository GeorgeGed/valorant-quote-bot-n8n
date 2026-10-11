#!/usr/bin/env python3
"""Print a finished batch of cards, ready to read in chat.

    python worker/show_batch.py /tmp/result.json

Cards are already composed in code by the pipeline; this just lays them out
with the evidence a reviewer needs: the timestamp link, the match score, any
Verify notes, and why the quote was picked.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}h{(s % 3600) // 60:02d}m{s % 60:02d}s"


def source_link(url: str, start: float) -> str:
    """Deep link into the source at the quote, for Twitch or YouTube.

    The two hosts spell time differently: Twitch wants ?t=1h02m03s, YouTube
    wants &t=3723s. Getting this wrong produces a link that silently opens at
    the beginning, which is worse than no link at all.
    """
    at = max(0, int(start) - 2)
    if "youtube.com" in url or "youtu.be" in url:
        joiner = "&" if "?" in url else "?"
        return f"{url}{joiner}t={at}s"
    return url.split("?")[0] + f"?t={clock(at)}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("result")
    parser.add_argument("--limit", type=int, default=40)
    args = parser.parse_args()

    data = json.loads(Path(args.result).read_text(encoding="utf-8"))
    quotes = data.get("quotes", [])[: args.limit]

    print(f"VOD {data.get('vod_id')} — {data.get('streamer')}")
    print(f"{data.get('stream_title', '')}")
    print(f"{data.get('words_transcribed', 0)} words · {len(quotes)} cards")
    rejections = data.get("rejections") or {}
    if rejections:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(rejections.items()))
        print(f"rejected: {summary}")
    # A run that dropped everything it found says so here, at the top, rather
    # than presenting an empty card list as a quiet stream.
    for note in data.get("warnings") or []:
        print(f"WARNING: {note}")

    for i, q in enumerate(quotes, 1):
        start = q["startSeconds"]
        link = source_link(q["vodUrl"], start)
        print("\n" + "=" * 74)
        print(f"[{i}] id={q.get('id', '')[:8]}  match={q['transcriptConfidence']}  {link}")
        if q.get("reason"):
            print(f"    why: {q['reason']}  |  shelf life: {q.get('shelfLife', '?')}")
        print()
        print(q["tweetDraft"])
        for note in q.get("verify", []) or []:
            print(f"\n  VERIFY: {note}")
        for fix in q.get("corrections", []) or []:
            print(f"  corrected: {fix}")

    print("\n" + "=" * 74)
    print(f"{len(quotes)} cards.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
