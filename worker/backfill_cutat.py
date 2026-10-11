#!/usr/bin/env python3
"""Stamp cutAt on clip cards written before the field existed.

The freshness guard used to age a clip card by its CREDIT LINE, which carries
the clip's upload date — not the date the words were said, and not the date the
desk cut them. A channel re-cutting an eight-day-old stream publishes today, so
17 of 18 cards were dropped as "stale (2-8d)" hours after being selected.

card_age_days now ages a clip by cutAt. These batches predate that field, so
their honest cut time is the batch file's mtime: the moment this desk wrote it.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    stamped = files = 0
    for path in sorted(Path("/tmp").glob("c-clip-*.json")):
        try:
            payload = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        quotes = payload.get("quotes") or []
        if not quotes:
            continue

        # The file's mtime IS when the desk cut these — not a guess.
        cut = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        touched = False
        for quote in quotes:
            if quote.get("sourceKind") == "clip" and not quote.get("cutAt"):
                quote["cutAt"] = cut.isoformat()
                stamped += 1
                touched = True
        if touched:
            path.write_text(json.dumps(payload, indent=1))
            files += 1

    print(f"stamped {stamped} card(s) across {files} batch file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
