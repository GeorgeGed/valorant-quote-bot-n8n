"""Which photo has been used for whom, so the same face never repeats.

This is the piece that matters most at volume. Thirty quotes from FNS in one day
means thirty cards, and thirty copies of the same photo makes the account look
automated. A photo already given to a person is never chosen again while an
unused one remains; when the pool is exhausted it wraps to least-recently-used,
so repeats are spread rather than clustered.

The file is read-modify-written under a lock, because two workers running at once
would otherwise interleave and silently drop one another's history — which shows
up later as a duplicate nobody can explain.
"""

from __future__ import annotations

import datetime
import fcntl
import json
import os
import tempfile
from pathlib import Path

from .dates import photo_date


class Rotation:
    # How long a shoot stays at the back of the wrap after it is used. Long enough
    # that one deck never repeats a frame, short enough that the newest shoot is
    # available again the next day.
    REUSE_COOLDOWN_SECONDS = 12 * 3600

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def seen(self, key: str) -> dict[str, str]:
        """{photo_id: iso timestamp} already used for this key."""
        return self._read().get(key.lower(), {})

    def _write(self, data: dict) -> None:
        """Atomically replace history so lock-free readers never see half JSON."""
        fd, temporary = tempfile.mkstemp(
            prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                Path(temporary).unlink()
            except FileNotFoundError:
                pass

    def remember(self, key: str, photo_ids: list[str]) -> None:
        lock = self.path.with_suffix(".lock")
        # Microseconds, not seconds: six cards for one speaker are reserved inside the same
        # second, so a second-resolution stamp makes every least-recently-used comparison
        # a tie and the wrap hands out the same frame to all of them.
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")
        with open(lock, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                data = self._read()
                bucket = data.setdefault(key.lower(), {})
                for pid in photo_ids:
                    bucket[pid] = stamp
                self._write(data)
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def seed_from_decks(self, batches_dir: Path) -> int:
        """Fold every photo the saved decks carried into the history; returns how many were new.

        The history file used to live in the image work folder, which the cloud job never saved, so
        every run started with an empty history and chose the same photos again: on 21 September
        curry's two photos had gone out three days running and johnqt's shoots two. The decks
        themselves are saved (vqd-data/batches), and each image there names its subject and photo,
        so the history can always be rebuilt from them. An existing, newer stamp is never replaced.
        """
        batches = Path(batches_dir)
        if not batches.is_dir():
            return 0
        found: dict[str, dict[str, str]] = {}
        for path in sorted(batches.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            quotes = data.get("quotes") if isinstance(data, dict) else None
            if not isinstance(quotes, list):
                continue
            stamp = datetime.datetime.fromtimestamp(
                path.stat().st_mtime, datetime.timezone.utc).isoformat(timespec="seconds")
            for quote in quotes:
                for image in (quote.get("images") or []) if isinstance(quote, dict) else []:
                    if not isinstance(image, dict):
                        continue
                    subject = str(image.get("subject") or "").strip().lower()
                    photo = str(image.get("photoId") or "").strip()
                    if subject and photo:
                        bucket = found.setdefault(subject, {})
                        bucket[photo] = max(bucket.get(photo, ""), stamp)
        if not found:
            return 0
        lock = self.path.with_suffix(".lock")
        with open(lock, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                data = self._read()
                added = 0
                for subject, photos in found.items():
                    bucket = data.setdefault(subject, {})
                    for photo, stamp in photos.items():
                        if photo not in bucket:
                            added += 1
                        if bucket.get(photo, "") < stamp:
                            bucket[photo] = stamp
                if added:
                    self._write(data)
                return added
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    @staticmethod
    def _group(candidate: dict) -> str:
        return str(candidate.get("rotation_group") or f"photo:{candidate['id']}")

    @classmethod
    def _group_token(cls, candidate: dict) -> str:
        return f"shoot:{cls._group(candidate)}"

    def remember_candidates(self, key: str, candidates: list[dict]) -> None:
        """Persist both exact photos and their shoot/event identities."""
        tokens: list[str] = []
        for candidate in candidates:
            tokens.extend((str(candidate["id"]), self._group_token(candidate)))
        self.remember(key, tokens)

    def _order_with_used(self, candidates: list[dict],
                         used: dict[str, str]) -> list[dict]:
        """Order candidates by unseen/LRU shoot, then unseen/LRU photo.

        One frame from each shoot is offered before a second frame from any
        shoot.  Existing flat photo-ID histories automatically count as shoot
        history, so rollout cannot make yesterday's near-duplicates fresh.
        """
        buckets: dict[str, list[dict]] = {}
        group_order: list[str] = []
        for candidate in candidates:
            group = self._group(candidate)
            if group not in buckets:
                buckets[group] = []
                group_order.append(group)
            buckets[group].append(candidate)

        def group_used_at(group: str) -> str | None:
            timestamps = [
                used[token]
                for token in [f"shoot:{group}", *(
                    str(candidate["id"]) for candidate in buckets[group]
                )]
                if token in used
            ]
            return max(timestamps) if timestamps else None

        def group_taken_at(group: str) -> int:
            return max((photo_date(candidate) for candidate in buckets[group]),
                       default=0)

        fresh_groups = [group for group in group_order
                        if group_used_at(group) is None]
        stale_groups = [group for group in group_order
                        if group_used_at(group) is not None]
        # Once every shoot has been used the pool wraps, and what comes back
        # should be this season rather than whatever happened to be used longest
        # ago. George, 28 September 2026: "make sure to always rotate images and
        # use modern/updated ones" — every one of the sixteen streamers on that
        # deck had run out of unused shoots, so the wrap decided all 154 cards.
        # Newest shoot first, least recently used breaking the tie, which still
        # spreads repeats instead of clustering them.
        #
        # MODERN-FIRST IS NOT THE SAME PHOTO FOREVER.
        #
        # Sorting the wrap on the date taken alone makes the newest shoot win
        # absolutely, so every card for one speaker in one deck gets the same
        # frame: FNS led cards 4, 5 and 6 of the 1 October deck with the same
        # Golden Carpet photo, because reserve's stamp only ever broke ties
        # between shoots taken on the same day. George: "remember we must be
        # constantly rotating images". A shoot used within the cooldown drops
        # behind the ones that were not, so the next card in the same deck takes
        # the next-newest frame, while tomorrow's deck is free to come back to
        # the newest one.
        cutoff = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(seconds=self.REUSE_COOLDOWN_SECONDS)
                  ).isoformat(timespec="seconds")

        def used_recently(group: str) -> bool:
            stamp = group_used_at(group)
            return bool(stamp) and stamp >= cutoff

        # Outside the cooldown the newest shoot leads, as George asked. Inside it the
        # least recently used leads, so the frame just handed to the previous card is
        # last in the queue for this one and a deck cannot repeat itself.
        cool = [g for g in stale_groups if not used_recently(g)]
        hot = [g for g in stale_groups if used_recently(g)]
        cool.sort(key=lambda group: (-group_taken_at(group), group_used_at(group) or ""))
        hot.sort(key=lambda group: (group_used_at(group) or "", -group_taken_at(group)))
        ordered_groups = fresh_groups + cool + hot

        for group in ordered_groups:
            fresh = [candidate for candidate in buckets[group]
                     if str(candidate["id"]) not in used]
            stale = sorted(
                (candidate for candidate in buckets[group]
                 if str(candidate["id"]) in used),
                key=lambda candidate: used[str(candidate["id"])],
            )
            buckets[group] = fresh + stale

        ordered: list[dict] = []
        depth = 0
        while any(depth < len(buckets[group]) for group in ordered_groups):
            ordered.extend(
                buckets[group][depth]
                for group in ordered_groups
                if depth < len(buckets[group])
            )
            depth += 1
        return ordered

    def order(self, candidates: list[dict], key: str) -> list[dict]:
        """Order candidates without reserving them; use reserve for selection."""
        return self._order_with_used(candidates, self.seen(key))

    def reserve(self, candidates: list[dict], key: str,
                want: int) -> list[dict]:
        """Choose and persist photos/shoots in one cross-process lock."""
        if want <= 0:
            return []
        lock = self.path.with_suffix(".lock")
        stamp = datetime.datetime.now(
            datetime.timezone.utc).isoformat(timespec="microseconds")
        with open(lock, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                data = self._read()
                bucket = data.setdefault(key.lower(), {})
                selected = self._order_with_used(candidates, bucket)[:want]
                for candidate in selected:
                    tokens = (str(candidate["id"]), self._group_token(candidate))
                    # What release() needs to put back, and what tells the card this photo
                    # has gone out before. Captured under the same lock as the write.
                    candidate["_reserved"] = {
                        "stamp": stamp,
                        "was": {token: bucket.get(token) for token in tokens},
                    }
                    for token in tokens:
                        bucket[token] = stamp
                if selected:
                    self._write(data)
                return selected
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def release(self, key: str, failed: list[dict],
                shipped: list[dict] | None = None) -> int:
        """Give back a reservation for a photo that never became a card.

        A RESERVATION IS NOT A USE.
        reserve() stamps before the photo is downloaded, cropped and identity-checked, so every
        frame the rails then refuse was recorded as "used" and its whole shoot with it. One card
        whose rails refuse everything marks the speaker's entire pool: measured on a 40-frame,
        28-shoot pool, 40 photos and 28 shoots stamped for zero images. In production on
        4 November 2026 johnqt took 160 reservations to publish 4 images and every one of his 35
        shoots was marked used; Coach Mini's whole pool - 108 photos, 18 shoots - was marked used
        on its first appearance in the ledger. Across 49 saved decks the ledger holds 3,931 photo
        tokens against 1,773 photos that ever shipped. That, not Riot's library, emptied the pools.

        This cannot create a repeat. A token is restored only when it still carries the stamp this
        reservation wrote (so a concurrent worker's use is never erased) and it is restored to the
        value it had before (so a photo that went out last week does not come back looking fresh).
        A shoot another image on the same card did ship from is kept: pass those candidates as
        `shipped`.
        """
        pending = [c for c in failed if isinstance(c.get("_reserved"), dict)]
        if not pending:
            return 0
        keep = {self._group_token(c) for c in (shipped or [])}
        lock = self.path.with_suffix(".lock")
        with open(lock, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                data = self._read()
                bucket = data.get(key.lower())
                if bucket is None:
                    return 0
                undone = 0
                for candidate in pending:
                    note = candidate.pop("_reserved")
                    for token, previous in note["was"].items():
                        if token in keep or bucket.get(token) != note["stamp"]:
                            continue
                        if previous is None:
                            bucket.pop(token, None)
                        else:
                            bucket[token] = previous
                        undone += 1
                if undone:
                    self._write(data)
                return undone
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def pick(self, candidates: list[dict], key: str, want: int) -> list[dict]:
        """Choose `want` candidates from distinct fresh/LRU shoots first."""
        return self.order(candidates, key)[:want]

    def unused_count(self, candidates: list[dict], key: str) -> int:
        """How many photos are still unused for this key — call it to warn early."""
        used = self.seen(key)
        return sum(1 for c in candidates if c["id"] not in used)

    def unused_group_count(self, candidates: list[dict], key: str) -> int:
        """How many distinct shoots have never been used for this subject."""
        used = self.seen(key)
        groups: dict[str, list[dict]] = {}
        for candidate in candidates:
            groups.setdefault(self._group(candidate), []).append(candidate)
        return sum(
            1
            for group, members in groups.items()
            if f"shoot:{group}" not in used
            and not any(str(member["id"]) in used for member in members)
        )
