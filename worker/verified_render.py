#!/usr/bin/env python3
"""Audit a private snapshot and atomically render that exact artifact."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from collect_batches import _audited_payload

WORKER = Path(__file__).parent


def rendered_card_count(path: Path) -> int:
    try:
        html = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0
    marked = html.count('data-review-card="1"')
    if marked:
        return marked
    classes = re.findall(r'class\s*=\s*["\']([^"\']*)["\']', html)
    return sum("card" in value.split() for value in classes)


def final_artifact_schema_ok(quote: object) -> bool:
    if not isinstance(quote, dict):
        return False
    for key in ("_batch", "_streamer", "verbatimQuote", "tweetDraft"):
        if not isinstance(quote.get(key), str) or not quote[key].strip():
            return False
    digest = quote.get("_auditedPostingDigest")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        return False
    return all(isinstance(quote.get(key), str) for key in ("sourceCredit", "streamCredit"))


def _without_rejected(data: dict, failed: set[int]) -> list[dict]:
    """The quotes the audit accepted, in their original order."""
    quotes = data.get("quotes") or []
    return [quote for index, quote in enumerate(quotes, 1) if index not in failed]


def _dropped_summary(data: dict, failed: set[int]) -> str:
    """Who lost cards, so a systematic defect is visible in the run log."""
    quotes = data.get("quotes") or []
    counts: dict[str, int] = {}
    for index in sorted(failed):
        if 1 <= index <= len(quotes):
            who = str(quotes[index - 1].get("_streamer") or "?")
            counts[who] = counts.get(who, 0) + 1
    return ", ".join(f"{who} x{n}" for who, n in
                     sorted(counts.items(), key=lambda kv: -kv[1])) or "unknown"


def _reaudited(
    data: dict,
    kept: list[dict],
    destination: Path,
    *,
    transcripts: tuple[Path, ...],
) -> tuple[dict, bytes] | None:
    """Audit the surviving cards as their own snapshot. None unless spotless."""
    pruned = dict(data)
    pruned["quotes"] = kept
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
            prefix=f".{destination.name}.pruned-", dir=destination.parent) as temporary:
        snapshot = Path(temporary) / "pruned.json"
        snapshot.write_text(
            json.dumps(pruned, ensure_ascii=False), encoding="utf-8")
        audited = _audited_payload(snapshot, transcripts=transcripts)
    if audited is None:
        return None
    data_again, failed_again, payload = audited
    if failed_again:
        print(f"re-audit still rejected {len(failed_again)} card(s): "
              f"{sorted(failed_again)}", file=sys.stderr)
        return None
    return data_again, payload


def render_verified(
    source: Path,
    destination: Path,
    render_args: list[str] | None = None,
    *,
    transcript_paths: list[Path] | tuple[Path, ...] = (),
    json_destination: Path | None = None,
) -> bool:
    """Render only the immutable bytes accepted by a complete final audit."""
    audited = _audited_payload(
        Path(source), transcripts=tuple(Path(item) for item in transcript_paths))
    if audited is None:
        print("final audit could not verify enriched artifact", file=sys.stderr)
        return False
    data, failed, payload = audited
    if failed:
        # A rejected card is dropped, not fatal.
        #
        # On 20 September one bad byline ("🎙️ Coach Mini Mini 🇬🇧") failed the
        # structure check on 65 of 81 cards, and because ANY rejection failed
        # the whole render, the other 16 verified cards were never built and
        # George woke up to no deck at all. Losing the defective cards is a
        # bad morning; losing the deck is a missed day.
        #
        # The immutability rule is kept: the surviving cards are written out
        # as a NEW snapshot and audited again from scratch, and only that
        # second, completely clean audit is rendered. Nothing unaudited, and
        # no partially audited bytes, ever reach the deck.
        print(
            f"final audit rejected {len(failed)} card(s): {sorted(failed)}",
            file=sys.stderr,
        )
        kept = _without_rejected(data, failed)
        if not kept:
            print("no card survived the final audit", file=sys.stderr)
            return False
        rebuilt = _reaudited(
            data, kept, destination,
            transcripts=tuple(Path(item) for item in transcript_paths))
        if rebuilt is None:
            print("pruned deck failed re-audit; refusing to render",
                  file=sys.stderr)
            return False
        data, payload = rebuilt
        print(f"dropped {len(failed)} rejected card(s), "
              f"rendering {len(kept)} verified card(s): "
              f"{_dropped_summary(audited[0], failed)}")
    quotes = data.get("quotes") if isinstance(data, dict) else None
    if not isinstance(quotes, list) or not quotes:
        print("final audit produced no publishable cards", file=sys.stderr)
        return False
    invalid = [index for index, quote in enumerate(quotes, 1)
               if not final_artifact_schema_ok(quote)]
    if invalid:
        print(f"final artifact schema rejected cards: {invalid}", file=sys.stderr)
        return False

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(
            prefix=f".{destination.name}.verified-",
            dir=destination.parent,
        ) as temporary:
            private_dir = Path(temporary)
            snapshot = private_dir / "audited.json"
            staged = private_dir / "deck.html"
            staged_json = private_dir / "cards.json"
            snapshot.write_bytes(payload)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(WORKER / "render_deck.py"),
                    str(snapshot),
                    "--out",
                    str(staged),
                    *(["--emit-json", str(staged_json)] if json_destination else []),
                    *[str(arg) for arg in (render_args or [])],
                ],
                capture_output=True,
                text=True,
                timeout=600,
            )
            if proc.returncode != 0 or not staged.is_file():
                print(
                    f"render failed: {(proc.stderr or proc.stdout or '').strip()}",
                    file=sys.stderr,
                )
                return False
            # render_deck reports every card it drops as stale; without passing that on, 15 cards vanished
            # from the 19 September deck with nothing in the log to say why.
            if proc.stdout:
                print(proc.stdout.strip())
            if rendered_card_count(staged) <= 0:
                print("render produced no publishable cards", file=sys.stderr)
                return False
            # Copy the JSON out BEFORE the temp dir closes, and only once
            # the deck itself is known good — a card list without a deck is a
            # record of something that was never published.
            if json_destination and staged_json.is_file():
                json_destination = Path(json_destination)
                json_destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged_json, json_destination)
            os.replace(staged, destination)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"verified render failed: {exc}", file=sys.stderr)
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--transcript", action="append", default=[])
    parser.add_argument("--transcripts-glob", action="append", default=[])
    parser.add_argument("--emit-json", type=Path, default=None,
                        help="also write the published cards as JSON")
    args, render_args = parser.parse_known_args()
    if args.transcript:
        transcripts = sorted({Path(item) for item in args.transcript})
    else:
        transcripts = sorted({
            Path(match)
            for pattern in args.transcripts_glob
            for match in glob.glob(pattern)
        })
    return 0 if render_verified(
        args.source,
        args.out,
        render_args,
        transcript_paths=transcripts,
        json_destination=args.emit_json,
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
