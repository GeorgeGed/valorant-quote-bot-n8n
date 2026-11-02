#!/usr/bin/env python3
"""What the VALORANT news desk has been reporting, as topics the quote deck can rank by.

The two desks are the same operation and were not speaking to each other. The news desk knew Hush had
shipped and knew every roster move of the last fortnight; the quote deck, ranking streamers talking
about exactly those things, knew none of it and scored the talk as ranked chatter.

So the news desk's own published stories become the quote deck's topic list. Nothing is hand-kept in
step: whatever the desk reported is what the deck listens for, and a topic ages out by itself.

    DATABASE_URL=$(gcloud secrets versions access latest --secret=desk-database-url) \\
        python3 worker/refresh_news_topics.py

Writes vqd-data/news-topics.json, which nightly.py already mirrors to the bucket. Hand-written topics
are preserved: anything in the file with "source": "hand" is kept exactly as it is, so George can add
something the news desk has not covered and a refresh will not wipe it.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
from pathlib import Path

OUT = Path(os.environ.get("VQD_NEWS_TOPICS")
           or (Path.home() / "vqd-data" / "news-topics.json"))
# A fortnight of the news desk's own output. Longer and the deck starts lifting quotes about a
# transfer everyone stopped discussing; shorter and a story that breaks on a Friday is cold by the
# time the weekend's VODs are transcribed.
WINDOW_DAYS = int(os.environ.get("VQD_NEWS_TOPIC_DAYS", "14"))
# Words that are not a topic however often the desk prints them.
SKIP = {"valorant", "riot", "vct", "the", "a", "an", "team", "esports", "roster", "none", ""}


def _rows(url: str) -> list[dict]:
    import pg8000.dbapi  # noqa: PLC0415 - optional, only this script needs it
    import urllib.parse as up

    parts = up.urlparse(url)
    conn = pg8000.dbapi.connect(
        user=up.unquote(parts.username or ""), password=up.unquote(parts.password or ""),
        host=parts.hostname or "", port=parts.port or 5432,
        database=(parts.path or "/").lstrip("/").split("?")[0], ssl_context=True)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            select s.kind, s.event, s.created_at
            from stories s
            where s.status in ('sending', 'sent')
              and s.created_at > now() - make_interval(days => %s)
            order by s.created_at desc
            """, (WINDOW_DAYS,))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


# A story the desk told once is a story. A subject it came back to is what the scene is TALKING
# about, which is the thing a streamer is likely to have an opinion on.
MIN_STORIES = int(os.environ.get("VQD_NEWS_TOPIC_MIN_STORIES", "2"))


def _topics_from(rows: list[dict]) -> list[dict]:
    """One topic per subject the desk kept coming back to, plus every game thing it named.

    SELECTIVITY IS THE WHOLE VALUE.
    The first version of this took every subject in the window: 321 topics, and 41% of a recent deck
    matched one. A boost that lands on half the cards is not a signal, it is the flat field again one
    storey up. Two rules fix it. A person or a team has to have been reported at least twice in the
    fortnight, which separates a running story from a routine LFT post. A game update contributes
    only its NAMED thing — the agent, the weapon, the map — never its headline, which is how a term
    like "NEW HUSH BUG" got in and matched nothing a human would ever say.
    """
    today = datetime.date.today()
    people: dict[str, dict] = {}
    counts: dict[str, int] = {}
    things: dict[str, dict] = {}
    thing_counts: dict[str, int] = {}

    for row in rows:
        event = row.get("event")
        if isinstance(event, str):
            try:
                event = json.loads(event)
            except ValueError:
                continue
        if not isinstance(event, dict):
            continue
        kind = str(row.get("kind") or "")

        if kind == "GAME_UPDATE":
            # ABOUT IT, NOT MENTIONING IT.
            # related_agents is every agent a patch note touches, which is how Killjoy, Sova, Skye
            # and Chamber became "news" — they are in every balance pass and in every gameplay
            # sentence ever spoken. Only the agent the story is ABOUT counts.
            named: list[str] = []
            if str(event.get("game_subject_type") or "").lower() in {"agent", "weapon", "map"}:
                named.append(str(event.get("game_subject") or ""))
            for item in named:
                item = item.strip()
                if not item or item.lower() in SKIP or len(item) < 3:
                    continue
                # ONE WORD, OR IT IS A HEADLINE.
                # Allowing spaces let in "NEW HUSH BUG", "HUSH AGENT MASTERY SKIN" and
                # "Sentinels and initiators" — none of which anybody says out loud.
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9/']{2,15}", item):
                    continue
                key = item.lower()
                thing_counts[key] = thing_counts.get(key, 0) + 1
                things.setdefault(key, {
                    "id": re.sub(r"[^a-z0-9]+", "-", key).strip("-"),
                    "label": item, "terms": [item], "kind": "GAME_UPDATE",
                    "added": today.isoformat(), "source": "news-desk",
                })
            continue

        # A PERSON, NOT A CLUB.
        # Every pro-scene quote names a team; naming NRG is not a sign the speaker is on the news.
        # A player the desk reported on twice in a fortnight is a running story, and the club rides
        # along as an extra term below so "is Chronicle leaving FNATIC" still matches.
        subject = str(event.get("person") or "").strip()
        if not subject or subject.lower() in SKIP or len(subject) < 2:
            continue
        if not subject or not re.search(r"[A-Za-z]", subject):
            continue
        key = subject.lower()
        counts[key] = counts.get(key, 0) + 1
        entry = people.setdefault(key, {
            "id": re.sub(r"[^a-z0-9]+", "-", key).strip("-"),
            "label": subject, "terms": [subject], "kind": kind,
            "added": today.isoformat(), "source": "news-desk",
        })
        # THE CLUB IS NOT A TERM.
        # Adding it looked helpful and was the single worst thing in this file: topic "keiko" carried
        # the term "NRG", so five cards about NRG's bracket run were flagged as keiko news. A person
        # topic matches that person's name and nothing else.
        _ = entry

    running = [t for key, t in people.items() if counts.get(key, 0) >= MIN_STORIES]
    for topic in running:
        topic["stories"] = counts.get(topic["label"].lower(), 0)
    # Killjoy and Sova turn up in any patch note and in every gameplay sentence ever spoken. A
    # game thing earns a topic the same way a player does: the desk came back to it.
    hot = []
    for key, topic in things.items():
        if thing_counts.get(key, 0) >= MIN_STORIES:
            topic["stories"] = thing_counts[key]
            hot.append(topic)
    return running + hot


def main() -> int:
    url = os.environ.get("DATABASE_URL", "").strip()
    kept_by_hand = []
    if OUT.is_file():
        try:
            existing = json.loads(OUT.read_text(encoding="utf-8"))
            kept_by_hand = [t for t in (existing.get("topics") or [])
                            if isinstance(t, dict) and t.get("source") == "hand"]
        except (OSError, ValueError):
            kept_by_hand = []
    # LEAVE IT ALONE RATHER THAN EMPTY IT.
    #
    # The first version wrote whatever it had whether or not it could reach the news desk, so running
    # it without DATABASE_URL replaced a good file with an empty one and the deck silently went back
    # to having no idea what was news. Yesterday's topics are worth far more than none, and nothing
    # about a missing credential says a story is over.
    if not url:
        print(f"DATABASE_URL is not set; leaving {OUT} exactly as it is", file=sys.stderr)
        return 1
    try:
        topics = kept_by_hand + _topics_from(_rows(url))
    except Exception as exc:  # noqa: BLE001 - a refresh must never leave a broken file
        print(f"news desk unreachable ({exc}); leaving {OUT} as it is", file=sys.stderr)
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(
        {"refreshed": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
         "window_days": WINDOW_DAYS, "topics": topics}, indent=1) + "\n", encoding="utf-8")
    by_hand = sum(1 for t in topics if t.get("source") == "hand")
    print(f"{len(topics)} topics written to {OUT} ({by_hand} hand-written, "
          f"{len(topics) - by_hand} from the news desk)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
