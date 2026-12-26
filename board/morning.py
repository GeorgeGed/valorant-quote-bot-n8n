#!/usr/bin/env python3
"""Every shell step of the unattended morning Quote Desk refresh, behind one command.

    board/morning check            published today already? is today's deck out?
    board/morning prep             build today's page and print exactly what to publish
    board/morning wait             block until a backgrounded prep finishes, then print it
    board/morning candidates       the words cards flagged as unknown names, with card text
    board/morning lookup NAME...   Liquipedia evidence for possible misheard names
    board/morning names 'JSON'     apply confirmed name repairs and rebuild the page
    board/morning stamp            record that today's page is published

Same-day top-ups (20 Dec 2026): once today's page is up, `check` and `prep` also look at
latest.json's fingerprint. When the cloud has rebuilt today's deck since the last publish,
check says TOP-UP and prep adds only the cards the page does not have yet (refresh.py
--topup): nothing on the page moves or goes, only new photo packs are sent, and each new
card says "New since HH:MM". stamp records the fingerprint, so an unchanged deck is
published once.

Cloud desk (21 Dec 2026): `stamp` and a `names` that repaired something end by handing the page to
the cloud desk (board/cloud_desk.py adopt), best effort, in one more line, so the cloud's next
top-up starts from these rows and keeps the name repairs. It never changes their exit code.
A morning `prep` starts by fetching the cards the cloud added while the Mac slept (cloud_desk.py
pull, 26 Dec 2026), also best effort, so the Mac's page never shows fewer cards than the cloud's.

Why it exists: every morning run from 12 to 14 Nov stalled for hours. Each time
the run improvised its own `python3 -c` to look inside desk-data.json, nobody
was at the Mac to approve the new command, and the run sat on the permission
prompt; a stuck run also blocks the later retries. The scheduled task may now
run only this script (a hook in ~/.claude/settings.json denies anything else
inside that task), so everything the run needs to see is printed here.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("QUOTE_BOARD_HOME", str(Path.home() / "quote-board")))
PUB = HOME / "pub"
STATE = HOME / "morning"
STATUS = STATE / "status.json"
MARKER = HOME / "published-date.txt"
PUBLISHED = HOME / "published-state.json"   # the last stamped publish: {date, at, fingerprint, cards, seen}
LATEST = "https://storage.googleapis.com/polymarketval-decks/latest.json"
DESK = "https://claude.ai/artifact/PDyRgGceFaN67H4ZWXagNV"
# The same page as the claude-artifacts tools name it. On 3 Dec 2026 the app replaced the
# Artifact tool (url + file_path + root/files map) with the claude-artifacts MCP server
# (slug + base_version + files [{as, path}] + remove), and every morning run that day
# built the deck and then could not publish it.
SLUG = "b3f8bfca-d9a3-498f-a8a1-fdf560915f02"
PY = REPO / ".venv" / "bin" / "python"
CMD = str(REPO / "board" / "morning")
LAST_TRY = "10:30"    # the cron's last slot is 10:35
REFRESH_LIMIT = 540   # seconds; under the Bash tool's 600s ceiling
LP_API = "https://liquipedia.net/valorant/api.php"
LP_GAP = 2.1          # Liquipedia asks for one request every 2 seconds
LOOKUP_LIMIT = 300    # seconds for one lookup call, well inside the Bash tool's 600s
FLAG = re.compile(r"[\U0001F1E6-\U0001F1FF]{2}")
ADOPT_WAIT = 60       # seconds stamp and names wait for the cloud adopt's line; it carries on after
ADOPT_LOG = Path.home() / "Library" / "Logs" / "quote-desk-adopt.log"
PULL_LIMIT = 90       # seconds a morning prep gives the cloud's kept cards, out of REFRESH_LIMIT


def today() -> str:
    return dt.datetime.now(ZoneInfo("Europe/London")).date().isoformat()


def now() -> str:
    return dt.datetime.now(ZoneInfo("Europe/London")).strftime("%H:%M")


def not_ready(latest_date, built_at="") -> str:
    if now() >= LAST_TRY:
        return (f"Stop and reply only: Today's deck never arrived (latest.json is {latest_date}"
                f"{', built ' + built_at if built_at else ''}). This was the last try today, so the desk "
                "still shows yesterday's cards.")
    return "Stop and reply only: Deck not ready yet; the next run will try again."


def published_today() -> bool:
    return MARKER.is_file() and MARKER.read_text().strip() == today()


def published_state() -> dict:
    """What today's last stamped publish showed. Before the first stamp that wrote
    published-state.json (20 Dec 2026) that is the deck the morning prep fetched."""
    try:
        st = json.loads(PUBLISHED.read_text())
        if st.get("date") == today():
            return st
    except (OSError, ValueError):
        pass
    try:
        latest = json.loads((HOME / "latest.json").read_text())
    except (OSError, ValueError):
        latest = {}
    prep = load_status()
    return {"date": today(), "at": prep.get("finished", "") if prep.get("date") == today() else "",
            "fingerprint": latest.get("fingerprint", ""), "cards": prep.get("cards"), "seen": []}


def save_published(st: dict) -> None:
    tmp = PUBLISHED.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(PUBLISHED)


def topup_due(latest: dict) -> bool:
    """Today's page is up and the cloud has rebuilt today's deck since (a new fingerprint)."""
    if not published_today() or latest.get("date") != today() or not latest.get("fingerprint"):
        return False
    pub = published_state()
    return latest["fingerprint"] != pub.get("fingerprint") and latest["fingerprint"] not in (pub.get("seen") or [])


def latest_deck() -> dict:
    req = urllib.request.Request(LATEST, headers={"User-Agent": "quote-board/1.0", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def save_status(**kw) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps({"date": today(), **kw}, ensure_ascii=False))
    tmp.replace(STATUS)


def load_status() -> dict:
    try:
        return json.loads(STATUS.read_text())
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- check

def cmd_check() -> int:
    if published_today():
        try:
            latest = latest_deck()
        except Exception:  # noqa: BLE001 - the page is up; a missed top-up waits for the next run
            latest = {}
        if topup_due(latest):
            pub = published_state()
            print(f"TOP-UP. Today's deck was rebuilt after the {pub.get('at') or 'morning'} publish "
                  f"(the deck now has {latest.get('cards')} cards, built {latest.get('built_at')}; "
                  f"the page shows {pub.get('cards') or '?'}).")
            print(f"Next: {CMD} prep")
            return 0
        print("ALREADY PUBLISHED TODAY. Stop and reply only: Already published today.")
        return 0
    try:
        latest = latest_deck()
    except Exception as e:  # network down at a dark wake, etc.
        print(f"NOT PUBLISHED. Could not read latest.json ({type(e).__name__}: {e}).")
        print("Stop and reply only: Deck not reachable; the next run will try again.")
        return 0
    if latest.get("date") != today():
        print(f"NOT PUBLISHED. Today's deck is not out yet (latest is {latest.get('date')}, "
              f"built {latest.get('built_at')}).")
        print(not_ready(latest.get("date"), latest.get("built_at", "")))
        return 0
    print(f"NOT PUBLISHED. Today's deck is out ({latest.get('cards')} cards, built {latest.get('built_at')}).")
    print(f"Next: {CMD} prep")
    return 0


# ---------------------------------------------------------------- prep

# Never a misheard person: VALORANT agents, maps and plain words the roster check trips on.
NOT_NAMES = {w.lower() for w in """
Astra Breach Brimstone Chamber Clove Cypher Deadlock Fade Gekko Harbor Iso Jett Kayo KAY/O Killjoy
Neon Omen Phoenix Raze Reyna Sage Skye Sova Tejo Veto Miks Viper Vyse Waylay Yoru Abyss Ascent Bind Breeze
Corrode Fracture Haven Icebox Lotus Pearl Split Sunset Open Qualifier Qualifiers Coach Head Final
Finals Champs Masters Kickoff Stage Playoffs Lowkey GOAT AWPer Vandal Phantom Operator Red Bull
Radiant Immortal Ascendant Diamond Platinum Chat Bro Yo Christmas""".split()}


def candidates(rows: list[dict]) -> list[dict]:
    """Cards whose notes flag a word as an unknown name, minus words that are never names."""
    out = []
    for c in rows:
        words = []
        for note in c.get("notes", []):
            m = re.match(r"'([^']+)' is not in roster\.json", note)
            if m and m.group(1).lower() not in NOT_NAMES and m.group(1) not in words:
                words.append(m.group(1))
        if words:
            out.append({"n": c["n"], "speaker": c.get("speaker", ""), "words": words,
                        "subjects": c.get("subjects") or [], "text": " ".join(c.get("text", "").split())})
    return out


def publish_steps(plan: dict) -> list[dict]:
    """The publishes to make, in order: removals first, then images in byte-capped batches.

    Removals go first so no version ever holds yesterday's files and today's at once. A
    version holds at most 511 files; with removals last, the three-day YouTube carry (each
    carried card's photos are renamed c* -> yt-* the next morning) put that union near 550
    on a normal day. refresh.plan() checks today's photos + the page against the cap.
    """
    steps = []
    remove = plan.get("remove", [])
    while remove:
        chunk, remove = remove[:200], remove[200:]
        steps.append({p: None for p in chunk})
    steps += [{p: p for p in batch} for batch in plan.get("batches", [])]
    return steps or [{}]


PAGE_FILE = {"as": "index.html", "path": str(PUB / "quote-desk.html")}


def publish_calls(steps: list[dict]) -> list[dict]:
    """publish_steps() as claude-artifacts publish_files calls: {"files": [...], "remove": [...]}.

    Same order, so the removals still come first and no version holds yesterday's photos and
    today's at once. publish_files changes only the files it names, so the page goes once, in
    the LAST call, after every photo it points at is already up.
    """
    calls = []
    for step in steps:
        call = {"files": [{"as": k, "path": str(PUB / k)} for k, v in step.items() if v],
                "remove": [k for k, v in step.items() if v is None]}
        if call["files"] or call["remove"]:
            calls.append(call)
    if not calls:
        calls.append({"files": [], "remove": []})
    calls[-1]["files"].append(dict(PAGE_FILE))
    return calls


def print_prep(st: dict) -> None:
    if st.get("topup"):
        gone = len(st.get("dropped") or [])
        print(f"TOP-UP OK at {st['finished']}: {len(st.get('new') or [])} new card(s) since {st.get('since')}, "
              f"{st['cards']} VALORANT cards on the page now. No photo is removed."
              + (f" {gone} card(s) not in English come off the page." if gone else ""))
    else:
        print(f"PREP OK at {st['finished']}: deck {st['deck_date']}, {st['cards']} VALORANT cards, "
              f"{st['youtube']} from YouTube.")
    if st.get("moved") or st.get("unsure"):
        print(f"VOD times: {st.get('moved', 0)} card(s) moved after checking the stream audio, "
              f"{st.get('unsure', 0)} not confirmed (their notes say why).")
    calls = publish_calls(st["steps"])
    print(f"\nPUBLISH: {len(calls)} publish_files call(s) to the Quote Desk, slug={SLUG}, in this order.")
    print("Before the first: get_artifact with that slug, and use its version as base_version. "
          "Every later call uses the version the previous publish returned. No other arguments.")
    for i, call in enumerate(calls, 1):
        print(f"\nPublish {i} of {len(calls)}: files =")
        print(json.dumps(call["files"], separators=(",", ":")))
        if call["remove"]:
            print("remove =")
            print(json.dumps(call["remove"], separators=(",", ":")))
        else:
            print("no remove")
    print(f"\nAfter every publish came back with a new version: {CMD} stamp")
    print(f"Then, for the name check: {CMD} candidates"
          + (" (it lists the new cards only)" if st.get("topup") else ""))


def prep_topup(started: str) -> int:
    """refresh.py --topup: the rebuilt deck's new cards onto the page that is up."""
    pub = published_state()
    if not PUBLISHED.exists() or json.loads(PUBLISHED.read_text()).get("date") != today():
        save_published(pub)   # the morning's state, before this run fetches a new latest.json
    since = pub.get("at") or "the morning"
    try:
        env = {**os.environ, "QUOTE_BOARD_REFRESH_DEADLINE": str(time.time() + REFRESH_LIMIT)}
        r = subprocess.run([str(PY), str(REPO / "board" / "refresh.py"), "--topup", since], cwd=REPO, env=env,
                           capture_output=True, text=True, timeout=REFRESH_LIMIT)
    except subprocess.TimeoutExpired:
        save_status(state="failed", started=started, error=f"refresh.py --topup ran over {REFRESH_LIMIT}s")
        print(f"PREP FAILED: the top-up ran over {REFRESH_LIMIT // 60} minutes and was stopped. "
              "Stop and report that; the next run will try again.")
        return 1
    if r.returncode == 4:   # the deck turned over to a new day while this ran
        line = "ALREADY PUBLISHED TODAY. Stop and reply only: Already published today."
        save_status(state="stop", started=started, finished=now(), line=line)
        print(line)
        return 0
    if r.returncode != 0:
        tail = (r.stderr or r.stdout)[-1200:]
        save_status(state="failed", started=started, error=tail)
        print("PREP FAILED: refresh.py --topup exited", r.returncode, "\n" + tail)
        return 1
    top = json.loads((HOME / "topup.json").read_text())
    if not top.get("new") and not top.get("dropped"):
        pub["seen"] = sorted(set(pub.get("seen") or []) | {top.get("fingerprint", "")})
        save_published(pub)
        line = (f"NOTHING NEW. The rebuilt deck has no card the page does not show already. "
                f"Stop and reply only: Deck rebuilt, nothing new since {since}.")
        save_status(state="stop", started=started, finished=now(), line=line)
        print(line)
        return 0
    rows = json.loads((HOME / "desk-data.json").read_text())
    plan = json.loads((HOME / "publish-plan.json").read_text())
    st = {
        "state": "ready", "started": started, "finished": now(), "topup": True, "since": since,
        "new": top["new"], "dropped": top.get("dropped") or [], "deck_date": top.get("date"), "cards": len(rows),
        "youtube": sum(1 for x in rows if "youtube" in x.get("vod", "")),
        "moved": 0, "unsure": 0, "steps": publish_steps(plan),
    }
    save_status(**st)
    print_prep(st)
    return 0


def pull_cloud(limit: float = PULL_LIMIT) -> None:
    """Best effort: the kept cards the cloud has and this Mac does not (board/cloud_desk.py pull). Only
    the cloud builds in the evening, so without them the Mac's page loses the last evening's cards,
    and until 26 Dec 2026 the cloud then lost them too."""
    if not adopt_wanted():
        return
    try:
        r = subprocess.run([str(PY), str(REPO / "board" / "cloud_desk.py"), "pull"], cwd=REPO,
                           env={**os.environ, "QUOTE_BOARD_HOME": str(HOME)}, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=limit)
        lines = [x for x in r.stdout.splitlines() if x.startswith("{")]
        s = json.loads(lines[-1]) if lines else {}
        if s.get("result") == "pulled":
            print(f"Cloud desk: {s.get('cards')} kept card(s) fetched from the cloud.")
            return
        why = s.get("error") or r.stderr.strip()[-200:] or f"exit {r.returncode}"
    except Exception as exc:  # noqa: BLE001 - the page is built from what the Mac has
        why = f"{type(exc).__name__}: {exc}"
    print(f"Cloud desk: its kept cards were not fetched ({why[:300]}). The page is built without them.")


def cmd_prep() -> int:
    topping = False
    if published_today():
        try:
            latest = latest_deck()
        except Exception:  # noqa: BLE001
            latest = {}
        if not topup_due(latest):
            print("ALREADY PUBLISHED TODAY. Stop and reply only: Already published today.")
            return 0
        topping = True
    STATE.mkdir(parents=True, exist_ok=True)
    lock = open(STATE / "prep.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"Another prep is running. Run: {CMD} wait")
        return 0
    started = now()
    save_status(state="running", started=started)
    if topping:
        return prep_topup(started)
    try:
        latest = latest_deck()
    except Exception as e:
        save_status(state="failed", started=started, error=f"latest.json: {e}")
        print(f"PREP FAILED: could not read latest.json ({e}). Reply: Deck not reachable; the next run will try again.")
        return 1
    if latest.get("date") != today():
        save_status(state="not_ready", started=started, latest=latest.get("date"))
        print(f"DECK NOT READY (latest is {latest.get('date')}). " + not_ready(latest.get("date"), latest.get("built_at", "")))
        return 0
    try:
        # refresh.py's VOD time check (board/vodcheck.py) fits itself inside what the pull leaves of this limit.
        deadline = time.time() + REFRESH_LIMIT
        pull_cloud()
        env = {**os.environ, "QUOTE_BOARD_REFRESH_DEADLINE": str(deadline)}
        r = subprocess.run([str(PY), str(REPO / "board" / "refresh.py")], cwd=REPO, env=env,
                           capture_output=True, text=True, timeout=max(60, deadline - time.time()))
    except subprocess.TimeoutExpired:
        save_status(state="failed", started=started, error=f"refresh.py ran over {REFRESH_LIMIT}s")
        print(f"PREP FAILED: refresh.py ran over {REFRESH_LIMIT // 60} minutes and was stopped. "
              "Stop and report that; the next run will try again.")
        return 1
    if r.returncode != 0:
        tail = (r.stderr or r.stdout)[-1200:]
        save_status(state="failed", started=started, error=tail)
        print("PREP FAILED: refresh.py exited", r.returncode, "\n" + tail)
        return 1
    rows = json.loads((HOME / "desk-data.json").read_text())
    plan = json.loads((HOME / "publish-plan.json").read_text())
    st = {
        "state": "ready", "started": started, "finished": now(),
        "deck_date": json.loads((HOME / "latest.json").read_text()).get("date"),
        "cards": len(rows),
        "youtube": sum(1 for x in rows if "youtube" in x.get("vod", "")),
        "moved": sum(1 for x in rows if x.get("atCheck") == "moved"),
        "unsure": sum(1 for x in rows if x.get("atCheck") in ("unconfirmed", "unchecked")),
        "steps": publish_steps(plan),
    }
    if st["deck_date"] != today():
        save_status(state="not_ready", started=started, latest=st["deck_date"])
        print(f"DECK NOT READY (built {st['deck_date']}). " + not_ready(st["deck_date"]))
        return 0
    save_status(**st)
    print_prep(st)
    return 0


def cmd_wait() -> int:
    """For when the prep Bash call outlived its timeout and went to the background."""
    deadline = time.time() + 540
    while time.time() < deadline:
        st = load_status()
        if st.get("date") == today() and st.get("state") != "running":
            break
        time.sleep(10)
    st = load_status()
    if st.get("date") != today():
        print(f"No prep has run today. Run: {CMD} prep")
    elif st.get("state") == "running":
        print(f"Prep still running since {st.get('started')}. Stop and report that; the next run will try again.")
    elif st.get("state") == "ready":
        print_prep(st)
    elif st.get("state") == "not_ready":
        print(f"DECK NOT READY (latest is {st.get('latest')}). " + not_ready(st.get("latest")))
    elif st.get("state") == "stop":
        print(st.get("line"))
    else:
        print("PREP FAILED:", st.get("error"))
    return 0


def cmd_candidates() -> int:
    try:
        rows = json.loads((HOME / "desk-data.json").read_text())
    except (OSError, ValueError):
        print(f"No desk data yet. Run {CMD} prep first.")
        return 1
    st = load_status()
    if st.get("topup") and st.get("date") == today():
        new = set(st.get("new") or [])
        rows = [r for r in rows if r.get("n") in new]
    cands = candidates(rows)
    print(f"{len(cands)} card(s) flag possible misheard names. Card text is shown whole; "
          "never open desk-data.json.")
    for c in cands:
        print(f"\n#{c['n']} {c['speaker']}  flagged: {', '.join(c['words'])}  subjects: {', '.join(c['subjects']) or '-'}")
        print("   " + c["text"])
    return 0


# ---------------------------------------------------------------- names

def roster() -> dict[str, dict]:
    """Every verified-flag person in the two hand-kept rosters, by lowercased handle and alias."""
    out: dict[str, dict] = {}
    for rel in ("config/editorial/roster.json", "worker/roster_supplement.json"):
        try:
            players = json.loads((REPO / rel).read_text()).get("players", [])
        except (OSError, ValueError):
            continue
        for p in players:
            if not p.get("flag") or not p.get("flag_verified", p.get("verified")):
                continue
            for k in [p.get("handle", "")] + list(p.get("aliases") or []):
                if k:
                    out.setdefault(k.lower(), {**p, "_file": rel})
    return out


def lp_get(params: dict) -> dict:
    url = LP_API + "?" + urllib.parse.urlencode({**params, "format": "json"})
    req = urllib.request.Request(url, headers={"User-Agent": "QuoteDeskNameCheck/1.0",
                                               "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


INFOBOX_KEYS = ("id", "ids", "alternate_ids", "name", "romanized_name", "country", "country2",
                "nationality", "team", "status", "role", "location", "region", "game")


def infobox(wikitext: str) -> dict:
    m = re.search(r"\{\{Infobox (player|team|person|caster|organization)", wikitext, re.I)
    if not m:
        return {}
    fields = {"kind": m.group(1).lower()}
    for k, v in re.findall(r"^\|\s*([a-z_0-9]+)\s*=\s*(.*)$", wikitext[m.start():], re.M):
        if k in INFOBOX_KEYS and v.strip() and k not in fields:
            fields[k] = re.sub(r"\[\[|\]\]|\{\{|\}\}", "", v.strip())[:80]
    return fields


def cmd_lookup(names: list[str]) -> int:
    if not names:
        print("usage: board/morning lookup NAME [NAME ...]")
        return 2
    people = roster()
    deadline = time.monotonic() + LOOKUP_LIMIT
    for i, name in enumerate(names[:12]):
        if time.monotonic() > deadline:
            print(f"\nnot looked up (time): {', '.join(names[i:12])}. Treat them as NOT confirmed.")
            break
        if i:
            time.sleep(LP_GAP)
        print(f"\n== {name}")
        try:
            hits = lp_get({"action": "opensearch", "search": name, "limit": 4, "namespace": 0,
                           "redirects": "resolve"})[1]
        except Exception as e:
            print(f"   Liquipedia unreachable ({type(e).__name__}). Treat as NOT confirmed.")
            continue
        if not hits:
            print("   no Liquipedia page. NOT confirmed.")
            continue
        for title in [h for h in hits if "/" not in h][:2]:  # skip /Results, /Matches subpages
            time.sleep(LP_GAP)
            try:
                pages = lp_get({"action": "query", "prop": "revisions", "rvprop": "content",
                                "rvslots": "main", "rvsection": 0, "titles": title})["query"]["pages"]
                text = next(iter(pages.values()))["revisions"][0]["slots"]["main"]["*"]
            except Exception:
                print(f"   {title}: page unreadable")
                continue
            box = infobox(text)
            known = people.get(title.lower()) or people.get(str(box.get("id", "")).lower())
            flag = f"  roster flag {known['flag']} ({known['_file']})" if known else "  not in the hand-kept rosters: use flag \"\""
            print(f"   {title}: {json.dumps(box, ensure_ascii=False)}{flag}")
    if len(names) > 12:
        print(f"\n(only the first 12 of {len(names)} names were looked up)")
    return 0


def cmd_names(arg: str) -> int:
    try:
        fixes = json.loads(arg)
        assert isinstance(fixes, list) and all(
            isinstance(f, dict) and isinstance(f.get("n"), int) and f.get("was") and f.get("now") for f in fixes)
    except (ValueError, AssertionError):
        print('usage: board/morning names \'[{"n":24,"was":"Terka","now":"Derke","flag":""}]\'')
        return 2
    people = roster()
    for f in fixes:
        want, known = f.get("flag", ""), people.get(f["now"].lower())
        if want and (not known or known["flag"] != want):
            print(f"#{f['n']} {f['now']}: flag {want} dropped — no verified roster entry carries it.")
            f["flag"] = ""
    STATE.mkdir(parents=True, exist_ok=True)
    path = STATE / f"names-{today()}.json"
    path.write_text(json.dumps(fixes, ensure_ascii=False))
    r = subprocess.run([str(PY), "board/apply_names.py", str(path)], cwd=REPO,
                       capture_output=True, text=True, timeout=REFRESH_LIMIT)
    print(r.stdout.strip())
    if r.returncode:
        print("FAILED:", (r.stderr or "")[-800:])
        return 1
    if not re.search(r"^#\d+: .+ -> ", r.stdout, re.M):
        print("NO REPAIR APPLIED (no card text matched). Do not publish again.")
        return 0
    r = subprocess.run([str(PY), "board/refresh.py", "--no-fetch"], cwd=REPO,
                       capture_output=True, text=True, timeout=REFRESH_LIMIT)
    print(r.stdout.strip()[-600:])
    if r.returncode:
        print("FAILED:", (r.stderr or "")[-800:])
        return 1
    if published_today():
        # A later top-up starts from the page's rows: give it the repaired ones.
        shutil.copyfile(HOME / "desk-data.json", HOME / "published-desk.json")
    print(f"\nRebuilt. Publish once more: get_artifact slug={SLUG} for base_version, then "
          f"publish_files with slug={SLUG}, that base_version and files =\n"
          f"{json.dumps([PAGE_FILE], separators=(',', ':'))}\nand no remove (the photos did not change).")
    if published_today():
        adopt_cloud()
    return 0


def adopt_wanted() -> bool:
    """Only the Mac's own desk adopts, never a test's or the cloud job's board home.
    QUOTE_DESK_ADOPT=1 or 0 says otherwise."""
    flag = os.environ.get("QUOTE_DESK_ADOPT", "").strip()
    if flag in ("0", "1"):
        return flag == "1"
    return HOME.expanduser().resolve() == (Path.home() / "quote-board").resolve()


def adopt_words(s: dict) -> str:
    if s.get("result") == "adopted":
        sent = s.get("sent") or {}
        return (f"this page is now the cloud build {s.get('build_id')} ({s.get('cards')} cards; "
                f"{sent.get('sent', 0)} photo pack(s) sent, {sent.get('copied', 0)} copied in the bucket).")
    if s.get("result") == "skipped":
        return f"nothing to adopt: {s.get('why')}."
    return f"not adopted ({s.get('result') or 'failed'}: {s.get('error') or s.get('why') or 'no reason given'})."


def adopt_cloud(wait: float = ADOPT_WAIT) -> None:
    """Best effort, never this command's exit code or output contract: make the page just stamped or
    repaired the cloud desk's live build (board/cloud_desk.py adopt --if-seeded). Without it the cloud's
    next top-up rebuilds from its own rows and the page swaps away from the name repairs. adopt can
    wait 10 minutes for a cloud run's lock, longer than a Bash call here may take, so it runs in its
    own session and carries on after `wait` seconds. One line either way; the whole run is in ADOPT_LOG."""
    if not adopt_wanted():
        return
    try:
        ADOPT_LOG.parent.mkdir(parents=True, exist_ok=True)
        if ADOPT_LOG.exists() and ADOPT_LOG.stat().st_size > 2_000_000:
            ADOPT_LOG.replace(ADOPT_LOG.with_name(ADOPT_LOG.name + ".1"))
        env = {**os.environ, "QUOTE_BOARD_HOME": str(HOME), "QUOTE_DESK_ADOPT_LOG": str(ADOPT_LOG)}
        with tempfile.TemporaryFile("w+") as out, open(ADOPT_LOG, "a") as err:
            proc = subprocess.Popen([str(PY), str(REPO / "board" / "cloud_desk.py"), "adopt", "--if-seeded"],
                                    cwd=REPO, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                    start_new_session=True)
            try:
                proc.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                print(f"Cloud desk: still sending this page; it carries on in the background (log {ADOPT_LOG}).")
                return
            out.seek(0)
            lines = [x for x in out.read().splitlines() if x.startswith("{")]
        s = json.loads(lines[-1]) if lines else {
            "result": "failed", "error": f"adopt exited {proc.returncode} without a summary (log {ADOPT_LOG})"}
        print("Cloud desk: " + adopt_words(s))
    except Exception as exc:  # noqa: BLE001 - the stamp or repair is done; only the cloud's copy failed
        print(f"Cloud desk: not adopted ({type(exc).__name__}: {exc})."[:400])


def cmd_stamp() -> int:
    st = load_status()
    if st.get("date") != today() or st.get("state") != "ready":
        print("Not stamped: today's prep has not finished. Publish only after `board/morning prep` says PREP OK.")
        return 1
    MARKER.write_text(today() + "\n")
    # What is on the page now: the next plan works its removals out from this.
    planned = HOME / "manifest.json"
    if planned.exists():
        (HOME / "published-manifest.json").write_text(planned.read_text())
    # ...and the next top-up starts from these rows and this fingerprint.
    rows = []
    if (HOME / "desk-data.json").exists():
        shutil.copyfile(HOME / "desk-data.json", HOME / "published-desk.json")
        rows = json.loads((HOME / "desk-data.json").read_text())
    try:
        latest = json.loads((HOME / "latest.json").read_text())
    except (OSError, ValueError):
        latest = {}
    save_published({"date": today(), "at": now(), "fingerprint": latest.get("fingerprint", ""),
                    "cards": len(rows), "seen": []})
    print(f"Stamped {today()} at {now()}. Next: {CMD} candidates")
    adopt_cloud()
    return 0


def main(argv: list[str]) -> int:
    cmd, rest = (argv[0], argv[1:]) if argv else ("help", [])
    if cmd == "check":
        return cmd_check()
    if cmd == "prep":
        return cmd_prep()
    if cmd == "wait":
        return cmd_wait()
    if cmd == "candidates":
        return cmd_candidates()
    if cmd == "lookup":
        return cmd_lookup(rest)
    if cmd == "names":
        return cmd_names(" ".join(rest))
    if cmd == "stamp":
        return cmd_stamp()
    print(__doc__)
    return 0 if cmd in ("help", "-h", "--help") else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
