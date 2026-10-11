"""Scan transcripts for player names the captions mangled.

Evidence first: rather than guessing which names break, this compares every
capitalised token in a real transcript against the roster and reports the ones
that look like a near-miss of a known player. Those are the candidates for a
repair rule.
"""

import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from editorial import load_roster  # noqa: E402


def known_names() -> dict[str, str]:
    """lowercase form -> canonical handle, for every player and alias."""
    out: dict[str, str] = {}
    for person in load_roster().get("players", []):
        handle = person.get("handle", "")
        if not handle:
            continue
        out[handle.lower()] = handle
        for alias in person.get("aliases", []) or []:
            out[alias.lower()] = handle
    return out


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: find_name_manglings.py TRANSCRIPT.json [...]")
        return 2

    known = known_names()
    counts: dict[str, int] = {}

    for path in sys.argv[1:]:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        text = " ".join(w["text"] for w in data.get("words", []))
        for token in re.findall(r"\b[A-Z][A-Za-z0-9]{2,}\b", text):
            counts[token] = counts.get(token, 0) + 1

    print(f"{len(counts)} distinct capitalised tokens\n")
    print("NEAR-MISSES of a roster name (likely caption manglings):")
    print(f"{'heard':18} {'x':>4}  {'likely':18} {'score':>5}")

    rows = []
    for token, n in counts.items():
        low = token.lower()
        if low in known:
            continue  # already correct
        best, score = "", 0.0
        for name, canonical in known.items():
            if abs(len(name) - len(low)) > 3:
                continue
            ratio = SequenceMatcher(None, low, name, autojunk=False).ratio()
            if ratio > score:
                best, score = canonical, ratio
        if score >= 0.70:
            rows.append((token, n, best, score))

    for token, n, best, score in sorted(rows, key=lambda r: -r[1])[:40]:
        print(f"{token:18} {n:>4}  {best:18} {score:.2f}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
