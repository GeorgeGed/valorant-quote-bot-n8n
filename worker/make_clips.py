#!/usr/bin/env python3
"""Cut a local audio clip for every quote in a batch.

The card claims a person said specific words at a specific second. The only way
to be sure is to listen. This cuts the exact span (plus a little air on either
side) straight from the VOD so the check takes seconds, not a scrub through a
six-hour stream.

    python worker/make_clips.py /tmp/batch.json --out ~/vqd-clips

Downloads each VOD's audio once and reuses it for every quote from that VOD.
Writes an index.md listing each clip beside its card text, so the review is
read-and-listen in one pass.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from audio import AudioError, download_audio, validate_vod_url  # noqa: E402
from show_batch import source_link  # noqa: E402

# The allowlist lives in audio.py. A second copy here silently drifted when
# YouTube was added, so every interview clip was refused as "not a canonical
# public VOD url" — one source of truth instead.


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}h{(s % 3600) // 60:02d}m{s % 60:02d}s"


def safe_stem(text: str, limit: int = 48) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return slug[:limit] or "clip"


def cut(source: Path, start: float, end: float, dest: Path, pad: float) -> None:
    """Extract one span with ffmpeg, padded so the quote is not clipped short."""
    begin = max(0.0, start - pad)
    duration = (end - start) + (pad * 2)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{begin:.2f}",
            "-i", str(source),
            "-t", f"{duration:.2f}",
            "-ac", "1", "-ar", "22050", "-b:a", "64k",
            str(dest),
        ],
        check=True,
        capture_output=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("result", help="pipeline output JSON")
    parser.add_argument("--out", default="clips", help="directory for the clips")
    parser.add_argument("--pad", type=float, default=2.0, help="seconds of air either side")
    parser.add_argument("--limit", type=int, default=0, help="only the top N cards")
    parser.add_argument(
        "--keep-source",
        action="store_true",
        help="keep the downloaded VOD audio (default: delete it after cutting)",
    )
    args = parser.parse_args()

    data = json.loads(Path(args.result).read_text(encoding="utf-8"))
    quotes = data.get("quotes", [])
    if args.limit:
        quotes = quotes[: args.limit]
    if not quotes:
        print("no quotes in that batch")
        return 1

    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    # One download per VOD, reused for every quote from it.
    sources: dict[str, Path] = {}
    rows: list[tuple[str, dict]] = []

    for index, quote in enumerate(quotes, 1):
        url = (quote.get("vodUrl") or data.get("vod_url") or "").strip()
        try:
            url = validate_vod_url(url)
        except AudioError as exc:
            print(f"[{index}] skipped: {exc}")
            continue

        if url not in sources:
            print(f"downloading audio for {url} ...")
            try:
                cache_dir = out_dir / ".source"
                cache_dir.mkdir(parents=True, exist_ok=True)
                sources[url] = download_audio(url, cache_dir)
            except Exception as exc:  # noqa: BLE001 - report and continue
                print(f"  download failed: {exc}")
                continue

        start = float(quote["startSeconds"])
        end = float(quote["endSeconds"])
        stem = f"{index:02d}-{safe_stem(quote.get('leadIn', 'quote'))}-{clock(start)}"
        dest = out_dir / f"{stem}.mp3"
        try:
            cut(sources[url], start, end, dest, args.pad)
        except subprocess.CalledProcessError as exc:
            print(f"[{index}] ffmpeg failed: {exc.stderr.decode()[:200]}")
            continue

        rows.append((dest.name, quote))
        print(f"[{index}] {dest.name}  ({end - start:.1f}s)")

    if not rows:
        print("no clips produced")
        return 1

    lines = [
        f"# Clip check — {data.get('streamer', '?')}",
        "",
        f"{len(rows)} clips from `{data.get('stream_title', '')}`.",
        "",
        "Listen to each clip and confirm the words match the card before posting.",
        "",
    ]
    for name, quote in rows:
        start = float(quote["startSeconds"])
        link = source_link(quote.get("vodUrl") or "", start)
        lines += [
            "---",
            "",
            f"### `{name}`",
            "",
            "```",
            quote.get("tweetDraft", ""),
            "```",
            "",
            f"- span: {clock(start)} → {clock(float(quote['endSeconds']))}",
            f"- transcript match: {quote.get('transcriptConfidence')}",
            f"- source: {link}",
        ]
        for fix in quote.get("corrections") or []:
            lines.append(f"- corrected: {fix}")
        for note in quote.get("verify") or []:
            lines.append(f"- VERIFY: {note}")
        lines.append("")

    index_path = out_dir / "index.md"
    index_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{len(rows)} clips + {index_path}")

    # The cached VOD audio is the expensive part to fetch and the cheap part to
    # keep: one 6.8-hour stream is several hundred MB, and a nightly run over
    # sixteen streamers would quietly fill the disk. The clips are what matter,
    # so the source is dropped unless explicitly kept.
    if not args.keep_source:
        source_dir = out_dir / ".source"
        if source_dir.exists():
            freed = sum(f.stat().st_size for f in source_dir.rglob("*") if f.is_file())
            shutil.rmtree(source_dir, ignore_errors=True)
            print(f"freed {freed / 1e6:.0f} MB of cached source audio "
                  f"(--keep-source to retain it)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
