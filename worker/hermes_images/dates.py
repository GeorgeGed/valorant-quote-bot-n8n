"""When a photo was taken.

Its own module because both the finder (which ranks candidates) and the rotation
(which decides what may repeat) need it, and the rotation must not import the
finder that imports it.
"""

from __future__ import annotations

import datetime


def photo_date(entry: dict) -> int:
    """Capture time; use upload time only when capture metadata is absent."""
    photo = (entry or {}).get("photo") or {}
    taken = str(photo.get("datetaken") or "").strip()
    if taken:
        try:
            parsed = datetime.datetime.fromisoformat(taken.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.timezone.utc)
            return int(parsed.timestamp())
        except (TypeError, ValueError, OverflowError, OSError):
            return 0
    raw = photo.get("dateupload") or 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0
