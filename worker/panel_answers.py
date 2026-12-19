"""Per-answer attribution for recordings with several speakers.

A podcast or a press conference has no single speaker, so its title cannot name
the byline, and the clip pass parked every one of them ("several speakers, held
for per-answer attribution"). What CAN name the speaker is the conversation
itself: someone asks "Martin, how did you go from Gentle Mates to Fnatic?" and a
first-person answer follows, or a speaker names himself. This module finds those
question -> answer spans and proves each one in code before any quote is cut:

1. A model reads the transcript and proposes spans, copying the naming words,
   the first words of the answer and its last words exactly as transcribed.
2. Code finds every copied phrase in the transcript. The naming words must sit
   in the question and resolve to exactly ONE person in the ROOM: the roster
   entries for the teams the channel, title and description name, plus players
   they name. Anyone outside the roster cannot be carded (flags come only from
   the roster), so they are never proposed.
3. A question to somebody else inside the answer ends it there: the text ties
   the words before it to him, not the words after.

Only text credits a line (George, 18 Dec 2026): the question that names him, or
his naming himself. Never voice or looks. A passage the text cannot tie to one
person makes no card. The cloud (clip_channels) runs exactly that. A local run
may add --diarization, which can only shorten a span or drop a card, never name
anybody. A span that does not pass every check is dropped, and the reason is
kept so the funnel can be counted.

    python worker/panel_answers.py URL --transcript n-clip-ID.json \
        --title "..." --channel Sentinels --description-file d.txt \
        [--diarization DIR] --out panel-ID.json   # lists the c-panel-* batches
"""

from __future__ import annotations

import argparse
import difflib
import json
import logging
import os
import re
import subprocess
import time
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("vqd.panel")

WORKER = Path(__file__).resolve().parent
REPO = WORKER.parent
ROSTER = Path(os.environ.get("EDITORIAL_CONFIG_DIR", str(REPO / "config" / "editorial"))) / "roster.json"

# An answer must start this soon after the question that names its speaker,
# and may run at most this long. Longer is not more quotes, it is more risk
# that the floor changed hands without anyone being named.
MAX_GAP_SECONDS = float(os.environ.get("VQD_PANEL_MAX_GAP", "45"))
MAX_ANSWER_SECONDS = float(os.environ.get("VQD_PANEL_MAX_ANSWER", "300"))
SECOND_PASS_MIN_WORDS = int(os.environ.get("VQD_PANEL_SECOND_PASS_MIN_WORDS", "150"))
# Diarization: a different anonymous voice for this many words in a row ends the answer.
TAKEOVER_WORDS = int(os.environ.get("VQD_PANEL_TAKEOVER_WORDS", "12"))
# A card whose words are more than this share another voice is vetoed.
FOREIGN_SHARE = float(os.environ.get("VQD_PANEL_FOREIGN_SHARE", "0.2"))
FOREIGN_RUN = int(os.environ.get("VQD_PANEL_FOREIGN_RUN", "5"))


def norm(token: str) -> str:
    token = unicodedata.normalize("NFKD", token)
    token = "".join(c for c in token if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", token.lower())


def tokens(text: str) -> list[str]:
    return [t for t in (norm(x) for x in re.split(r"[\s\u2014\u2013/-]+", text)) if t]


def resolve_word(text: str, members: list["Member"]) -> "Member | None":
    """The room member one transcript word names ("all—I" is two words, neither a name)."""
    hits = {m.handle: m for m in (resolve(t, members) for t in tokens(text)) if m is not None}
    return next(iter(hits.values())) if len(hits) == 1 else None


# ---------------------------------------------------------------- the room

@dataclass
class Member:
    handle: str
    team: str
    flag: str
    flag_verified: bool
    role: str
    keys: set[str] = field(default_factory=set)      # exact spoken forms
    fuzzy: set[str] = field(default_factory=set)     # forms a near-miss may match


def load_roster(path: Path = ROSTER) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _team_codes(text: str, teams: dict) -> set[str]:
    """Team codes whose code or name appears as words in the text."""
    words = " " + " ".join(tokens(text)) + " "
    found = set()
    for code, info in teams.items():
        names = {code}
        if isinstance(info, dict):
            for k in ("name", "full_name", "short", "aliases"):
                v = info.get(k)
                if isinstance(v, str):
                    names.add(v)
                elif isinstance(v, list):
                    names.update(x for x in v if isinstance(x, str))
        for name in names:
            key = " ".join(tokens(name))
            if len(key.replace(" ", "")) >= 3 and f" {key} " in words:
                found.add(code)
                break
    return found


def team_code(name: str, teams: dict) -> str:
    """The roster code for a team name, code or alias ("G2 Esports" -> "G2"), or ''."""
    want = " ".join(tokens(name or ""))
    if not want:
        return ""
    for code, info in teams.items():
        names = {code}
        if isinstance(info, dict):
            names.add(str(info.get("name") or ""))
            names.update(a for a in info.get("aliases") or [] if isinstance(a, str))
        if any(" ".join(tokens(n)) == want for n in names if n):
            return code
    return ""


def room(channel: str, title: str, description: str, roster: dict | None = None,
         only_team: str = "") -> list[Member]:
    """Everyone the recording can be about: the named teams' roster, plus named players.

    Bounded on purpose. A name said in the room resolves only against these
    people, so "Martin" can mean marteen here without meaning every Martin in
    the game, and nobody outside the roster can be given a byline.

    `only_team` is for a team panel (a press conference, "The new FNATIC roster talks about..."):
    the people answering are that team, so an opponent the title or the questions name is not
    in the room and cannot be handed an answer.
    """
    roster = roster or load_roster()
    teams = roster.get("teams") or {}
    text = " ".join([channel or "", title or "", description or ""])
    codes = _team_codes(text, teams)
    said = set(tokens(text))
    # The title and description, for the nicknames: a spoken form like "Hero" counts for hiro only
    # in a video that names hiro, so the word in ordinary speech credits nobody.
    listed = set(tokens(" ".join([title or "", description or ""])))
    nicknames = panel_nicknames()
    if only_team:
        code = team_code(only_team, teams)
        codes = {code} if code else set()
        said = set()
    out: list[Member] = []
    for p in roster.get("players") or []:
        handle = str(p.get("handle") or "")
        if not handle:
            continue
        named = norm(handle) in said
        if p.get("team") not in codes and not named:
            continue
        m = Member(handle=handle, team=str(p.get("team") or ""), flag=str(p.get("flag") or ""),
                   flag_verified=bool(p.get("flag_verified")), role=str(p.get("role") or ""))
        m.keys.add(norm(handle))
        m.fuzzy.add(norm(handle))
        for alias in p.get("aliases") or []:
            parts = tokens(alias)
            if not parts:
                continue
            if len(parts) == 1:
                m.keys.add(parts[0])
                m.fuzzy.add(parts[0])
            else:
                m.keys.add("".join(parts))
                # "john qt" is said "John": inside the room the first word is enough.
                if len(parts[0]) >= 3:
                    m.keys.add(parts[0])
        real = [x for x in tokens(str(p.get("real_name") or "")) if x not in PARTICLES]
        for i, part in enumerate(real):
            if len(part) >= 3:
                m.keys.add(part)
                if i == 0:
                    m.fuzzy.add(part)
        forms = nicknames.get(norm(handle))
        if forms and (m.keys & listed):
            m.keys.update(forms)           # exact only: a near miss of a nickname proves nothing
        out.append(m)
    return out


def panel_nicknames(path: Path | None = None) -> dict[str, set[str]]:
    """norm(handle) -> the spoken forms worker/panel_nicknames.json lists for that player."""
    path = path or Path(__file__).with_name("panel_nicknames.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, set[str]] = {}
    for handle, row in (data.get("players") or {}).items():
        forms = {norm(f) for f in (row.get("forms") or []) if norm(f)}
        if forms:
            out[norm(handle)] = forms
    return out


# Name particles are not names: "van" and "der" from "Van Der Walt" are words people say.
PARTICLES = {"van", "der", "den", "de", "da", "das", "dos", "del", "la", "le", "el", "al", "bin", "von", "ter"}


def _english() -> set[str]:
    """Lower-case dictionary words. A near-miss of a name that is also a word ("valid"
    for valin) is the word. Proper nouns in the list are capitalised and so excluded."""
    for path in ("/usr/share/dict/words", "/usr/share/dict/american-english"):
        try:
            return {w.strip() for w in open(path, encoding="utf-8", errors="ignore") if w[:1].islower()}
        except OSError:
            continue
    return set()


ENGLISH = _english()


def resolve(token: str, members: list[Member]) -> Member | None:
    """The one room member a spoken token names, or None when none or several do."""
    t = norm(token)
    if len(t) < 3 or t in PARTICLES:
        return None
    exact = [m for m in members if t in m.keys]
    if len({m.handle for m in exact}) == 1:
        return exact[0]
    if exact:
        return None
    if len(t) < 4 or t in ENGLISH:
        return None
    near = [m for m in members
            if any(k[:1] == t[:1] and difflib.SequenceMatcher(None, t, k).ratio() >= 0.8
                   for k in m.fuzzy if len(k) >= 4)]
    if len({m.handle for m in near}) == 1:
        return near[0]
    return None


# ---------------------------------------------------------- finding phrases

def find_phrase(words: list[dict], phrase: str, lo: int = 0, hi: int | None = None,
                floor: float = 0.8) -> tuple[int, int] | None:
    """Word index range [i, j) of the best fuzzy match for `phrase` in words[lo:hi]."""
    want = tokens(phrase)
    if not want:
        return None
    hi = len(words) if hi is None else min(hi, len(words))
    have = [norm(w["text"]) for w in words]
    n = len(want)
    best, best_at = 0.0, None
    for i in range(max(0, lo), max(lo, hi - n + 1)):
        window = [x for x in have[i:i + n] if x]
        if not window or window[0][:1] != want[0][:1] and window[-1][:1] != want[-1][:1]:
            continue
        r = difflib.SequenceMatcher(None, " ".join(want), " ".join(window)).ratio()
        if r > best:
            best, best_at = r, i
            if r >= 0.999:
                break
    if best_at is None or best < floor:
        return None
    return best_at, best_at + n


# ------------------------------------------------------------ diarization

def word_labels(words: list[dict], diar_dir: Path | None, step: float = 450.0) -> list[str | None]:
    """An anonymous voice label per word, aligned across diarization chunks.

    Chunk i covers [i*step, i*step + step + overlap). Labels are only
    consistent inside one chunk, so a chunk's labels are joined to the previous
    chunk's through the words both chunks heard. Unmatched labels stay their own.
    """
    if not diar_dir or not Path(diar_dir).is_dir():
        return [None] * len(words)
    chunks = []
    for path in sorted(Path(diar_dir).glob("c*.json"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0)):
        data = json.loads(path.read_text())
        chunks.append((int(data["chunk"]), data["segments"]))
    chunks.sort()

    def label_in(segs: list[dict], t: float) -> str | None:
        for s in segs:
            if s["start"] - 0.05 <= t <= s["end"] + 0.05:
                return s["speaker"]
        return None

    seg_by_chunk = dict(chunks)
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    for i, _ in chunks:
        if i + 1 not in seg_by_chunk:
            continue
        lo, hi = (i + 1) * step, (i + 1) * step + 15.0
        votes: dict[tuple[str, str], int] = {}
        for w in words:
            mid = (w["start"] + w["end"]) / 2
            if lo <= mid < hi:
                a, b = label_in(seg_by_chunk[i], mid), label_in(seg_by_chunk[i + 1], mid)
                if a and b:
                    votes[(a, b)] = votes.get((a, b), 0) + 1
        taken = set()
        for (a, b), n in sorted(votes.items(), key=lambda kv: -kv[1]):
            if n >= 3 and b not in taken and a not in taken:
                parent[find(b)] = find(a)
                taken.update((a, b))

    out: list[str | None] = []
    for w in words:
        mid = (w["start"] + w["end"]) / 2
        i = int(mid // step)
        segs = seg_by_chunk.get(i) or seg_by_chunk.get(i - 1) or []
        lab = label_in(segs, mid)
        out.append(find(lab) if lab else None)
    return out


def majority(labels: list[str | None]) -> str | None:
    counts: dict[str, int] = {}
    for lab in labels:
        if lab:
            counts[lab] = counts.get(lab, 0) + 1
    return max(counts, key=counts.get) if counts else None


def trim_at_takeover(labels: list[str | None], start: int, end: int, mine: str | None = None) -> int:
    """New end index: where another voice holds the floor for TAKEOVER_WORDS words.

    Only once he has said something: a host's "go ahead" straight after the
    question is an interjection inside the answer, not the end of it.
    """
    mine = mine or majority(labels[start:end])
    if not mine:
        return end
    spoken = run = 0
    for i in range(start, end):
        lab = labels[i]
        if lab == mine:
            spoken += 1
            run = 0
        elif lab:
            run += 1
            if run >= TAKEOVER_WORDS and spoken >= 15:
                return i - run + 1
    return end


def foreign_voice(labels: list[str | None], words: list[dict], start: float, end: float,
                  answerer: str | None) -> str:
    """Why a card's words are not all the answerer's voice, or '' when they are."""
    if not answerer:
        return ""
    idx = [i for i, w in enumerate(words) if w["start"] >= start - 0.05 and w["end"] <= end + 0.05]
    labs = [labels[i] for i in idx if labels[i]]
    if len(labs) < 3:
        return ""
    other = sum(1 for x in labs if x != answerer)
    run = best = 0
    for x in labs:
        run = run + 1 if x != answerer else 0
        best = max(best, run)
    if other / len(labs) > FOREIGN_SHARE or best >= FOREIGN_RUN:
        return f"{other} of {len(labs)} words in another voice (longest run {best})"
    return ""


# ------------------------------------------------------------- proposals

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answers"],
    "properties": {"answers": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["who", "basis", "name_words", "question_quote",
                     "answer_first_words", "answer_last_words", "first_person_words"],
        "properties": {
            "who": {"type": "string"},
            "basis": {"type": "string", "enum": ["named question", "self-named"]},
            "name_words": {"type": "string"},
            "question_quote": {"type": "string"},
            "answer_first_words": {"type": "string"},
            "answer_last_words": {"type": "string"},
            "first_person_words": {"type": "string"},
        }}}},
}

PROMPT = """This is the transcript of "{title}", from the {channel} YouTube channel. Several people talk in it.

The people it can be about (handle, team, how the name may be said or transcribed):
{people}

Find every ANSWER where the conversation itself says who is answering. Only two kinds count:
- "named question": a question or hand-over names the person it is for ("Martin, how did you...", "question for Kiko", "so for you, Valyn, I'll guess...", "the next person would be Martin"), and that person's own first-person answer follows.
- "self-named": the speaker names himself ("I'm Rob", "me, Valyn, I think...").

Never use anything else. Not who usually talks, not tone, not what a person would likely say, not facts about their career, not a name said later. A question to "both of you" or "you guys" names nobody: skip its answers. If the person answering is not in the list above, skip it. If another person might have answered instead, skip it.

For each answer copy, EXACTLY as transcribed (misspellings included):
- name_words: the word(s) that name him, e.g. "Valen" or "Kiko"
- question_quote: 6 to 20 consecutive words of the question that include name_words
- answer_first_words: the first 6 to 12 words of his answer
- answer_last_words: the last 6 to 12 words of his answer, before anyone else takes over. When you are unsure where it ends, end it earlier.
- first_person_words: 4 to 10 words from inside his answer where he speaks for himself ("I left", "for me it's a seven")
who is the handle from the list.

The answer starts where HE starts talking. Others often chip in first ("I'd give you a nine", "Oh shit"): those words are not his answer, start after them. If the question is handed on to someone else ("Martin, you got an answer? Jake?"), the answer belongs to the last person named, or skip it.

TRANSCRIPT ({minutes} minutes, a time mark every ~15 seconds):
{transcript}
"""


def timed_text(words: list[dict], every: float = 15.0) -> str:
    lines, cur, mark = [], [], None
    for w in words:
        if mark is None or w["start"] - mark >= every:
            if cur:
                lines.append(cur)
            mark = w["start"]
            cur = [f"[{int(mark // 60):02d}:{int(mark % 60):02d}]"]
        cur.append(w["text"])
    if cur:
        lines.append(cur)
    return "\n".join(" ".join(x) for x in lines)


def people_lines(members: list[Member]) -> str:
    rows = []
    for m in members:
        said = sorted(k for k in m.keys if k != norm(m.handle))
        rows.append(f"- {m.handle} ({m.team or 'no team'}, {m.role or 'player'})"
                    + (f": said {', '.join(said)}" if said else ""))
    return "\n".join(rows)


WINDOW_SECONDS = float(os.environ.get("VQD_PANEL_WINDOW", "600"))
WINDOW_OVERLAP = 120.0


def propose(words: list[dict], members: list[Member], title: str, channel: str,
            api_key: str, model: str) -> list[dict]:
    """Proposals from overlapping ten-minute windows.

    One pass over an hour missed about a third of the named questions (measured
    on the 17 Dec 2026 Sentinels podcast: 16 proposals where a read found 22).
    A window keeps the model's attention on a few minutes at a time.
    """
    from openai import OpenAI

    client = OpenAI(api_key=api_key)
    end = words[-1]["end"] if words else 0.0
    out: list[dict] = []
    start = 0.0
    while start < end:
        chunk = [w for w in words if start <= w["start"] < start + WINDOW_SECONDS]
        start += WINDOW_SECONDS - WINDOW_OVERLAP
        if len(chunk) < 30:
            continue
        prompt = PROMPT.format(title=title, channel=channel, people=people_lines(members),
                               minutes=int((chunk[-1]["end"] - chunk[0]["start"]) // 60) + 1,
                               transcript=timed_text(chunk))
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": "panel_answers", "strict": True, "schema": SCHEMA}},
        )
        usage = getattr(response, "usage", None)
        try:
            from quotes import _record_usage
            _record_usage(model, getattr(usage, "prompt_tokens", 0), getattr(usage, "completion_tokens", 0))
        except Exception as exc:  # noqa: BLE001 - spend logging must not lose the proposals
            log.warning("could not record panel spend: %s", exc)
        out.extend(json.loads(response.choices[0].message.content or "{}").get("answers", []))
    return out


# ------------------------------------------------------------ verification

def diar_text(diar_dir: Path | None, start: float, end: float) -> str:
    if not diar_dir or not Path(diar_dir).is_dir():
        return ""
    out = []
    for path in Path(diar_dir).glob("c*.json"):
        for s in json.loads(path.read_text())["segments"]:
            if s["end"] >= start and s["start"] <= end:
                out.append(s["text"])
    return " ".join(out)


def handover_cut(words: list[dict], start: int, end: int, members: list[Member], him: str) -> int:
    """Where a question to somebody else inside words[start:end] begins, or `end`.

    "... so yeah, I'm excited. What about you, Martin?" hands the floor to Martin. Everything
    after it may be Martin, and the text cannot say otherwise, so the answer ends there.
    """
    sentence, names_other = start, False
    for i in range(start, end):
        x = resolve_word(words[i]["text"], members)
        if x is not None and x.handle != him:
            names_other = True
        text = words[i]["text"].rstrip("\"'\u201d\u2019)")
        if text.endswith(("?", ".", "!")):
            if text.endswith("?") and names_other:
                return max(start, sentence)
            sentence, names_other = i + 1, False
    return end


# A name followed by one of these, with no comma or question mark between, is the subject of a
# sentence about him ("Benji is", "Benji said", "Benji's flex"), not somebody being spoken to.
_ABOUT_NEXT = {"is", "was", "isnt", "wasnt", "said", "says", "saying", "thinks", "thought", "has",
               "had", "hasnt", "does", "did", "doesnt", "didnt", "will", "wont", "would", "can",
               "cant", "could", "wants", "wanted", "told", "tells", "mentioned", "knows", "knew",
               "plays", "played", "likes", "liked", "gets", "got", "also", "always", "never",
               "just", "really", "s"}


def said_about(words: list[dict], k: int) -> bool:
    """Whether the name at words[k] is spoken about him rather than to him."""
    raw = str(words[k].get("text") or "").strip()
    if raw.rstrip("\"'\u201d\u2019)").endswith((",", "?", "!", ".", ":")):
        return False                       # "Benji, ..." / "... Benji?" is said to him
    if re.search(r"['\u2019]s$", raw, re.I):
        return True                        # "Benji's flex", "Valyn's team"
    if k + 1 < len(words):
        nxt = re.sub(r"[^a-z]", "", str(words[k + 1].get("text") or "").lower())
        return nxt in _ABOUT_NEXT
    return False


def verify(proposals: list[dict], words: list[dict], members: list[Member],
           labels: list[str | None], diar_dir: Path | None = None) -> tuple[list[dict], list[dict]]:
    """Proposals that pass every check, and the ones that did not with the reason."""
    by_handle = {m.handle.lower(): m for m in members}
    kept, dropped = [], []
    for p in proposals:
        def drop(why: str) -> None:
            dropped.append({**p, "dropped": why})

        m = by_handle.get(str(p.get("who") or "").lower())
        if not m:
            drop("not in the room roster")
            continue
        if not m.flag_verified or not m.flag:
            drop("roster flag not verified")
            continue
        q = find_phrase(words, p.get("question_quote", ""))
        if not q:
            drop("question words not found in the transcript")
            continue
        qs, qe = q
        # The naming words must be IN the question, and must resolve to him alone. A name said
        # ABOUT him ("what Benji is saying is he wanted Kix") is somebody else talking about him:
        # only a name said TO him hands him the floor.
        named, about_him = None, False
        for k in range(max(0, qs - 2), min(len(words), qe + 2)):
            for t in tokens(words[k]["text"]):
                hit = resolve(t, members)
                if hit is not None and hit.handle == m.handle:
                    if said_about(words, k):
                        about_him = True
                        continue
                    named = t
                    break
            if named is not None:
                break
        if named is None and about_him:
            drop("the question talks about him, not to him")
            continue
        if named is None:
            # The speech model mangled the name ("for your violin" for "for you, Valyn").
            # A second transcription of the same seconds may have heard it: that reads
            # the word that was said, it does not identify a voice.
            other = tokens(diar_text(diar_dir, words[qs]["start"] - 3, words[qe - 1]["end"] + 3))
            named = next((t for t in other if (hit := resolve(t, members)) is not None
                          and hit.handle == m.handle), None)
            if named is None:
                drop("the question does not name him in either transcription")
                continue
        # One person per question: "for you two, John and Valen" names nobody in particular.
        others = {x.handle for w in words[qs:qe] if (x := resolve_word(w["text"], members)) is not None}
        if others - {m.handle}:
            drop("the question names more than one person")
            continue
        # Nobody else named between the question and the answer.
        a = find_phrase(words, p.get("answer_first_words", ""), lo=max(0, qe - 3), hi=qe + 160)
        if not a or words[a[0]]["start"] - words[qe - 1]["end"] > MAX_GAP_SECONDS:
            drop("answer start not found soon after the question")
            continue
        a_start = a[0]
        between = [resolve_word(w["text"], members) for w in words[qe:a_start]]
        if any(x is not None and x.handle != m.handle for x in between):
            drop("someone else is named between the question and the answer")
            continue
        b = find_phrase(words, p.get("answer_last_words", ""), lo=a_start, hi=a_start + 900)
        if not b:
            drop("answer end not found")
            continue
        a_end = b[1]
        if words[a_end - 1]["end"] - words[a_start]["start"] > MAX_ANSWER_SECONDS:
            cut = a_start
            while cut < a_end and words[cut]["end"] - words[a_start]["start"] <= MAX_ANSWER_SECONDS:
                cut += 1
            a_end = cut
        a_end = handover_cut(words, a_start, a_end, members, m.handle)
        if not find_phrase(words, p.get("first_person_words", ""), lo=a_start, hi=a_end):
            drop("no first-person words of his inside the answer")
            continue
        # His own answer does not talk about him in the third person: "like Martine,
        # I just let him say whatever" is somebody else answering a question put to Martin.
        own = [i for i in range(a_start + 3, a_end)
               if (x := resolve_word(words[i]["text"], members)) is not None and x.handle == m.handle]
        if own:
            drop(f"the answer names him at {int(words[own[0]]['start'] // 60)}:{int(words[own[0]]['start'] % 60):02d}, "
                 "so someone else is talking")
            continue
        voice = None
        if any(labels):
            # Diarization never names anyone. It can show that the "answer" is
            # still the questioner talking, and where another voice takes over.
            asked = majority(labels[qs:qe])
            voice = majority(labels[a_start:a_end])
            if voice is None or voice == asked:
                drop("the answer is in the questioner's voice")
                continue
            share = sum(1 for x in labels[a_start:a_end] if x == voice) / max(1, sum(1 for x in labels[a_start:a_end] if x))
            if share < 0.6:
                drop(f"no one voice holds the answer ({share:.0%})")
                continue
            while a_start < a_end and labels[a_start] not in (voice, None):
                a_start += 1
            a_end = trim_at_takeover(labels, a_start, a_end, voice)
        if a_end - a_start < 12:
            drop("answer too short once another voice takes over")
            continue
        kept.append({"who": m.handle, "team": m.team, "flag": m.flag, "basis": p.get("basis"),
                     "named": named, "q": (qs, qe), "a": (a_start, a_end),
                     "question": " ".join(w["text"] for w in words[qs:qe]),
                     "questionAt": round(words[qs]["start"], 2),
                     "answerStart": round(words[a_start]["start"], 2),
                     "answerEnd": round(words[a_end - 1]["end"], 2),
                     "voice": voice})
    # The same question proposed twice (overlapping windows) is one answer: keep the longer.
    kept.sort(key=lambda s: (s["q"][0], -(s["a"][1] - s["a"][0])))
    unique: list[dict] = []
    for s in kept:
        if unique and (s["q"][0] < unique[-1]["q"][1] or abs(s["a"][0] - unique[-1]["a"][0]) <= 3):
            dropped.append({"who": s["who"], "question_quote": s["question"],
                            "dropped": "overlaps an earlier answer"})
            continue
        unique.append(s)
    # A later question ends an earlier answer.
    for prev, nxt in zip(unique, unique[1:]):
        if prev["a"][1] > nxt["q"][0]:
            prev["a"] = (prev["a"][0], max(prev["a"][0] + 1, nxt["q"][0]))
            prev["answerEnd"] = round(words[prev["a"][1] - 1]["end"], 2)
    short = [s for s in unique if s["a"][1] - s["a"][0] < 12]
    for s in short:
        dropped.append({"who": s["who"], "question_quote": s["question"], "dropped": "answer too short"})
    unique = [s for s in unique if s["a"][1] - s["a"][0] >= 12]
    return unique, dropped


# ------------------------------------------------------ punctuation

def diar_tokens(diar_dir: Path | None, step: float = 450.0) -> list[tuple[float, float, str]]:
    """(segment start, segment end, surface word) from the diarized text, primary chunk only."""
    if not diar_dir or not Path(diar_dir).is_dir():
        return []
    out = []
    for path in Path(diar_dir).glob("c*.json"):
        data = json.loads(path.read_text())
        lo = int(data["chunk"]) * step
        for seg in data["segments"]:
            if not (lo <= seg["start"] < lo + step):
                continue
            for word in seg["text"].split():
                out.append((seg["start"], seg["end"], word))
    out.sort(key=lambda x: x[0])
    return out


def punctuate(words: list[dict], diar: list[tuple[float, float, str]]) -> int:
    """Copy punctuation onto unpunctuated transcript words from a second transcription.

    Whisper sometimes returns a whole chunk lower-case with no full stops
    (21:00-38:30 of the 17 Dec Sentinels podcast), and an unpunctuated passage
    can never render as the three lines a card needs, so the one-liner rail
    rejected keiko's whole NRG answer. The diarized transcription of the same
    seconds kept its punctuation. Only words that are the SAME word in both
    (compared without case and punctuation) take the other's surface form, so
    no word is ever changed, added or dropped. Returns how many words changed.
    """
    if not diar or not words:
        return 0
    changed = 0
    have = [norm(w["text"]) for w in words]
    i = 0
    while i < len(words):
        # Work in one-minute windows so the alignment stays local.
        t0 = words[i]["start"]
        j = i
        while j < len(words) and words[j]["start"] < t0 + 60:
            j += 1
        theirs = [d for d in diar if t0 - 8 <= d[0] <= words[j - 1]["end"] + 8]
        ours = have[i:j]
        sm = difflib.SequenceMatcher(None, ours, [norm(d[2]) for d in theirs], autojunk=False)
        for block in sm.get_matching_blocks():
            for k in range(block.size):
                w = words[i + block.a + k]
                surface = theirs[block.b + k][2]
                if norm(surface) != norm(w["text"]) or not norm(surface):
                    continue
                if re.search(r"[.!?,;:]$", w["text"]) or w["text"][:1].isupper():
                    continue
                new = surface.strip()
                if new != w["text"]:
                    w["text"] = new
                    changed += 1
        i = j
    return changed


PUNCT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["text"],
                "properties": {"text": {"type": "string"}}}

PUNCT_PROMPT = """Add punctuation and capital letters to this transcript of one person talking. Change NOTHING else: keep every word, in order, spelt exactly as it is, including "like", "you know", "um" and repeated words. Do not add, remove, merge, split or correct any word. Only add . , ? ! and capitals.

{text}"""


def needs_punctuation(words: list[dict]) -> bool:
    """Fewer than one sentence end per 25 words: whisper dropped the punctuation here."""
    ends = sum(1 for w in words if re.search(r"[.!?]$", w["text"]))
    return len(words) >= 25 and ends * 25 < len(words)


def repunctuate(words: list[dict], api_key: str, model: str) -> int:
    """Punctuate an unpunctuated answer in place, words unchanged. Returns words changed.

    The model only adds marks; code checks the result is the same word sequence
    (case and punctuation aside) and gives up otherwise, so the card is still
    the speaker's words exactly. An unpunctuated answer can never render as the
    three lines a card needs: the one-liner rail rejected keiko's 88-second NRG
    answer for it (17 Dec 2026), and the timings there were flat, so pauses
    could not stand in for full stops.
    """
    from openai import OpenAI

    original = [w["text"] for w in words]
    client = OpenAI(api_key=api_key)
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": PUNCT_PROMPT.format(text=" ".join(original))}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": "punctuated", "strict": True, "schema": PUNCT_SCHEMA}},
        )
        usage = getattr(response, "usage", None)
        try:
            from quotes import _record_usage
            _record_usage(model, getattr(usage, "prompt_tokens", 0), getattr(usage, "completion_tokens", 0))
        except Exception:  # noqa: BLE001
            pass
        out = json.loads(response.choices[0].message.content or "{}").get("text", "").split()
    except Exception as exc:  # noqa: BLE001 - an unpunctuated answer is still an answer
        log.warning("punctuation call failed: %s", exc)
        return 0
    if [norm(x) for x in out if norm(x)] != [norm(x) for x in original if norm(x)]:
        log.info("punctuation rejected: the model changed the words")
        return 0
    k = changed = 0
    for w in words:
        if not norm(w["text"]):
            continue
        while k < len(out) and not norm(out[k]):
            k += 1
        if k < len(out) and out[k] != w["text"]:
            w["text"] = out[k]
            changed += 1
        k += 1
    return changed


# -------------------------------------------------------------- cutting

def cut_span(span: dict, words: list[dict], url: str, title: str, transcript: dict,
             work: Path, env: dict, stem: str, second_pass: bool = True,
             deadline: float | None = None) -> tuple[Path | None, dict]:
    """Run the normal quote selection on one verified answer, with its speaker as the streamer.

    One batch per answer, because a batch has ONE streamer: collect_batches
    credits every quote in a file to the file's streamer. `deadline` (a
    time.monotonic() value) bounds every step, so a clip pass that runs this
    never overruns the budget it was given.
    """
    def left(cap: float) -> float:
        return cap if deadline is None else min(cap, deadline - time.monotonic())

    a0, a1 = span["a"]
    span_words = [dict(w) for w in words[a0:a1]]
    # Whisper's word times are not always in order ("out" 2324.98 before "dropped," 2324.94), and
    # the auditor reads words by time, so keiko's NRG card failed as "not the transcript's words".
    for prev, w in zip(span_words, span_words[1:]):
        if w["start"] < prev["start"]:
            w["start"] = prev["start"]
            w["end"] = max(w["end"], w["start"])
    if needs_punctuation(span_words) and env.get("OPENAI_API_KEY"):
        n = repunctuate(span_words, env["OPENAI_API_KEY"], env.get("OPENAI_QUOTE_MODEL", "gpt-5.4"))
        log.info("  %s %ss: punctuated %d word(s)", span["who"], span["answerStart"], n)
    sub = {**{k: v for k, v in transcript.items() if k not in ("words", "segments")},
           "words": span_words, "segments": [],
           "panelAnswer": {k: span[k] for k in ("who", "basis", "named", "question", "questionAt")}}
    # n-clip-/c-clip- names: the deck pairs a batch with its transcript by name
    # (c-X with n-X), and the dense second pass writes its scratch file as x-clip-.
    sub_path = work / f"n-clip-{stem}.json"
    out = work / f"c-clip-{stem}.json"
    sub_path.write_text(json.dumps(sub))
    # The answer alone does not say what it answers: "the management was the
    # biggest reason I left" names no team, so the substance rail and the picker
    # both passed over marteen's Gentle Mates answer. The question rides in the
    # title, where the picker reads the topic; it is never part of the quote.
    # A stretch credited by the stream match answers no question.
    if span.get("question"):
        title = f"{title} | asked {span['who']}: {span['question'][:220]}"
    cmd = [sys.executable, str(WORKER / "pipeline.py"), url, "--streamer", span["who"],
           "--title", title, "--dry-run", "--from-transcript", str(sub_path), "--output", str(out)]
    if span.get("basis") == "stream match" and os.environ.get("VQD_REACTION_CARDS", "1") == "1":
        # A watch-party stretch: a judgement on a named player or team in the match is a take here.
        env = {**env, "VQD_REACTION_CARDS": "1"}
    budget = left(float(os.environ.get("VQD_PANEL_SELECT_TIMEOUT", "600")))
    if budget < 60:
        return None, {}
    try:
        # Bounded: one select call hung for 32 minutes on 18 Dec 2026 with no output.
        proc = subprocess.run(cmd, cwd=str(REPO), capture_output=True, text=True, env=env,
                              check=False, timeout=budget)
    except subprocess.TimeoutExpired:
        log.warning("select timed out for %s at %ss", span["who"], span["answerStart"])
        out.unlink(missing_ok=True)
        return None, {}
    if proc.returncode != 0 or not out.is_file():
        log.warning("select failed for %s at %ss: %s", span["who"], span["answerStart"],
                    (proc.stderr or proc.stdout)[-300:])
        out.unlink(missing_ok=True)
        return None, {}
    payload = json.loads(out.read_text())
    # The dense second pass reads a long answer again for takes the first pass left. A stretch of a
    # few sentences has none to leave, and the second read doubled the cost of every short one.
    if second_pass and len(span_words) >= SECOND_PASS_MIN_WORDS and left(900) >= 60:
        try:
            from clip_channels import second_pass as dense_pass
            payload["quotes"] = dense_pass(payload.get("quotes", []), url, span["who"], title,
                                           sub_path, env, int(left(900)))
        except Exception as exc:  # noqa: BLE001 - the first pass ships as it was
            log.warning("second pass failed for %s: %s", span["who"], exc)
    return out, payload


def video_stem(url: str) -> str:
    """The recording's part of a batch name: the YouTube id, or "tw" + the Twitch VOD id.

    A Twitch VOD has no "v=". Without its own branch every Twitch VOD's answers shared the stem
    "httpswwwtwitchtv", so one VOD's answer could pass for another's already-cut batch.
    """
    twitch = re.search(r"twitch\.tv/videos/(\d+)", url or "")
    if twitch:
        return f"tw{twitch.group(1)}"
    return re.sub(r"[^A-Za-z0-9_-]", "", (url or "").rsplit("v=", 1)[-1])[:16] or "video"


def _same_person(login: str, handle: str) -> bool:
    """Whether a streamer login (the stream match's speaker) is this roster handle."""
    if norm(login) == norm(handle):
        return True
    try:
        from editorial import find_person
        person = find_person(login)
    except Exception:  # noqa: BLE001 - no roster, no match
        person = None
    return bool(person and norm(person.handle) == norm(handle))


def stream_spans(words: list[dict], work: Path, upload_date: str, video: str) -> tuple[list[dict], dict]:
    """Spans credited by the stream match (stream_match), and its counts for the funnel."""
    import stream_match
    found = stream_match.match(words, work, upload_date, video)
    counts = {k: v for k, v in found.items() if k != "segments"}
    counts["segments"] = len(found["segments"])
    spans = []
    for seg in found["segments"]:
        a0, a1 = seg["a"]
        at = round(words[a0]["start"], 2)
        spans.append({"who": seg["login"], "team": "", "flag": "", "basis": "stream match",
                      "named": "", "q": (a0, a0), "a": (a0, a1), "question": "", "questionAt": at,
                      "answerStart": at, "answerEnd": round(words[a1 - 1]["end"], 2),
                      "voice": None, "note": stream_match.note(seg),
                      "vod": seg["vod"], "vodAt": round(seg["vodAt"], 1)})
    return spans, counts


_FLAG = re.compile("[\U0001F1E6-\U0001F1FF]{2}")


def _phrases(text: str, size: int = 8) -> set[tuple[str, ...]]:
    """8-word phrases, as collect_batches.phrase_shingles cuts them for its duplicate check."""
    w = re.findall(r"[a-z0-9']+", (text or "").lower())
    return {tuple(w[i:i + size]) for i in range(len(w) - size + 1)}


def carried_cards(work: Path, login: str, vod: str, video: str) -> list[tuple[str, set]]:
    """(where, phrases) for every card already cut from this streamer's VOD `vod`.

    The streamer's own Twitch batch of that VOD, and other uploads' stream-match cards of it. A
    compilation is cut from a broadcast the desk already reads, and several channels cut the same
    moment: a card from it whose words are already a card is a repeat, not more content.
    """
    out = []
    for path in [work / f"c-{login}-{vod}.json", *work.glob("c-clip-*.json")]:
        if path.name.startswith(f"c-clip-{video}"):
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        is_twitch = not path.name.startswith("c-clip-")
        if not is_twitch and str((data.get("streamSpan") or {}).get("vod")) != str(vod):
            continue
        where = f"{login}'s Twitch VOD {vod}" if is_twitch else f"another upload ({path.name[7:18]})"
        for q in data.get("quotes") or []:
            out.append((where, _phrases(q.get("verbatimQuote", ""))))
    return out


_DECK_CACHE: dict[str, list[tuple[str, set]]] = {}


def deck_cards(days: int | None = None, today=None, fetch=None) -> list[tuple[str, set]]:
    """(where, phrases) for every card on the last `days` published decks.

    The decks are what George has already been shown, and the Quote Desk carries YouTube cards
    from them for days. A card cut now whose words are already on one of them is a repeat, so a
    backfill of old uploads adds only what no deck has carried. Read from the public deck bucket;
    a deck that cannot be read is skipped, never guessed.
    """
    import datetime as _dt
    import urllib.request
    today = today or _dt.datetime.now(_dt.timezone.utc).date()
    bucket = os.environ.get("VQD_DECK_BUCKET", "polymarketval-decks")
    prefix = os.environ.get("VQD_DECK_PREFIX", "decks")

    def _get(url: str) -> dict:
        with urllib.request.urlopen(url, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))

    fetch = fetch or _get
    if days is None:
        days = int(os.environ.get("VQD_DECK_REPEAT_DAYS", "7") or 0)
    out = []
    for back in range(days):
        day = (today - _dt.timedelta(days=back)).isoformat()
        url = f"https://storage.googleapis.com/{bucket}/{prefix}/{day}.json"
        if url not in _DECK_CACHE:
            try:
                cards = fetch(url).get("cards") or []
                _DECK_CACHE[url] = [(f"the {day} deck", _phrases(c.get("text", ""))) for c in cards]
            except Exception:  # noqa: BLE001 - a missing deck carries nothing
                _DECK_CACHE[url] = []
        out.extend(_DECK_CACHE[url])
    return out


def twitch_cards(work: Path, login: str, lo: int, hi: int) -> list[tuple[str, set]]:
    """(where, phrases) for every card in this streamer's own Twitch batches with a VOD id in [lo, hi]."""
    out = []
    for path in work.glob("c-*-*.json"):
        m = re.match(r"^c-(?P<login>[a-z0-9_]+)-(?P<vod>\d{6,})\.json$", path.name, re.I)
        if not m or path.name.startswith("c-clip-") or not lo <= int(m.group("vod")) <= hi:
            continue
        if not _same_person(m.group("login"), login):
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        for q in data.get("quotes") or []:
            out.append((f"{m.group('login')}'s Twitch VOD {m.group('vod')}",
                        _phrases(q.get("verbatimQuote", ""))))
    return out


def cross_check(named: list[dict], streamed: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Named answers the stream match does not contradict, the stream spans left, and the drops.

    An answer whose words are in ANOTHER streamer's own VOD was that streamer talking, whatever name
    was said before it ("Canezerra, what was that?" at the screen). A stream span inside an answer
    the question already credits to the same man adds nothing, so the answer keeps it.
    """
    def overlaps(x: dict, y: dict) -> bool:
        return min(x["a"][1], y["a"][1]) > max(x["a"][0], y["a"][0])

    kept, dropped = [], []
    for n in named:
        other = next((s for s in streamed if overlaps(n, s) and not _same_person(s["who"], n["who"])), None)
        if other:
            dropped.append({"who": n["who"], "question_quote": n["question"],
                            "dropped": f"the answer's words are in {other['who']}'s own VOD"})
            continue
        kept.append(n)
    left = [s for s in streamed if not any(overlaps(s, n) for n in kept)]
    return kept, left, dropped


def run(url: str, transcript_path: Path, title: str, channel: str, description: str = "",
        upload_date: str = "", work: Path | None = None, env: dict | None = None, *,
        team: str = "", diar: Path | None = None, second_pass: bool = True,
        proposals_path: Path | None = None, deadline: float | None = None,
        stream: bool = False, named: bool = True) -> dict:
    """Credit a recording answer by answer and cut one batch per answer.

    `team` makes it a team panel: only that team is in the room. With no `diar` (the cloud), only
    text credits a line. Proposals are saved to `proposals_path` and an answer whose batch is
    already on disk is not cut again, so a run the deadline stops is finished by the next one
    without paying twice.

    `stream` adds the stream match: a stretch whose words are in one streamer's own Twitch VOD and
    in no other transcript the desk holds is credited to that streamer (stream_match). `named=False`
    skips the named-question read, for compilations of watch parties, where a name said at the
    screen is somebody watching, not a question put to him.

    Returns {"batches": new batch paths, "earlier": batches an earlier run wrote, "cards": cards in
    the new batches, "proposed", "verified", "dropped", "vetoed", "complete", "stream"}.
    """
    env = dict(os.environ if env is None else env)
    work = Path(work or Path(transcript_path).parent)
    transcript = json.loads(Path(transcript_path).read_text())
    words = transcript["words"]
    members = room(channel, title, description, only_team=team) if named else []
    if named:
        log.info("room: %d roster entries (%s)", len(members),
                 ", ".join(sorted({m.team for m in members if m.team})) or "none")
    result = {"batches": [], "earlier": [], "cards": 0, "proposed": 0, "verified": [],
              "dropped": [], "vetoed": [], "complete": True, "stream": {}}
    if not words or (not members and not stream):
        return result
    labels = word_labels(words, diar)

    proposals: list[dict] = []
    spans: list[dict] = []
    dropped: list[dict] = []
    if members:
        model = env.get("OPENAI_QUOTE_MODEL", "gpt-5.4")
        if proposals_path and Path(proposals_path).is_file():
            proposals = json.loads(Path(proposals_path).read_text())
        else:
            proposals = propose(words, members, title, channel, env["OPENAI_API_KEY"], model)
            if proposals_path:
                Path(proposals_path).write_text(json.dumps(proposals, indent=1))
        spans, dropped = verify(proposals, words, members, labels, diar)
    if stream:
        streamed, result["stream"] = stream_spans(words, work, upload_date, video_stem(url))
        spans, streamed, contradicted = cross_check(spans, streamed)
        dropped += contradicted
        log.info("stream match: %d stretch(es) credited (%s); %d runs shared with another source",
                 len(streamed), ", ".join(sorted({s["who"] for s in streamed})) or "none",
                 result["stream"].get("shared", 0))
        spans = sorted(spans + streamed, key=lambda s: s["a"][0])
    result.update(proposed=len(proposals), verified=spans, dropped=dropped)
    log.info("answers: %d proposed, %d verified, %d dropped", len(proposals), len(spans), len(dropped))
    for d in dropped:
        log.info("  dropped %s: %s (%s)", d.get("who"), d.get("dropped"), (d.get("question_quote") or "")[:80])

    fixed = punctuate(words, diar_tokens(diar))
    if fixed:
        log.info("punctuation: %d unpunctuated words took the second transcription's punctuation", fixed)
    from clip_channels import curated_topic_title, iso_upload_date
    curated = curated_topic_title(title)
    env["MAX_PROPOSALS_PER_CHUNK"] = env.get("VQD_CLIP_MAX_PROPOSALS", "30")
    env["MAX_QUOTES_PER_VOD"] = env.get("VQD_CLIP_MAX_QUOTES", "30")
    uploaded = iso_upload_date(upload_date) if upload_date else ""
    now = datetime.now(timezone.utc).isoformat()
    video = video_stem(url)
    jobs = []
    for span in spans:
        stem = f"{video}-{span['who']}-{int(span['answerStart'])}"
        done = work / f"c-clip-{stem}.json"
        try:
            if json.loads(done.read_text()).get("panelDone"):
                result["earlier"].append(str(done))
                continue
        except (OSError, ValueError):
            pass
        jobs.append((span, stem))

    def cut(job: tuple[dict, str]) -> tuple[dict, Path | None, dict]:
        span, stem = job
        if deadline is not None and deadline - time.monotonic() < 90:
            return span, None, {}
        path, payload = cut_span(span, words, url, curated, transcript, work, env, stem,
                                 second_pass=second_pass, deadline=deadline)
        return span, path, payload

    # Answers are independent, so they are cut a few at a time: one at a time, a compilation's
    # dozen stretches took longer than a clip pass has.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, int(env.get("VQD_PANEL_WORKERS", "4")))) as pool:
        outcomes = list(pool.map(cut, jobs))
    result.setdefault("repeats", [])
    for span, path, payload in outcomes:
        if path is None:
            if deadline is not None and deadline - time.monotonic() < 90:
                result["complete"] = False
                log.info("  budget spent: %s %ss waits for the next run", span["who"], span["answerStart"])
            continue
        carried = (carried_cards(work, span["who"], span["vod"], video)
                   if span.get("vod") and os.environ.get("VQD_STREAM_REPEATS", "drop") == "drop" else [])
        if os.environ.get("VQD_STREAM_REPEATS", "drop") == "drop":
            carried = carried + deck_cards()
        kept = []
        for q in payload.get("quotes", []):
            why = foreign_voice(labels, words, float(q.get("startSeconds") or 0),
                                float(q.get("endSeconds") or 0), span["voice"])
            if why:
                result["vetoed"].append({"who": span["who"], "quote": q.get("verbatimQuote", ""), "why": why})
                continue
            # A watch-party line is a take because it names who it judges. One that names nobody
            # ("He's a pro, man. He's good.") can be kept or dropped: VQD_REACTION_NEEDS_NAME=1
            # drops it. Every named roster player or team carries a flag, so no flag, no name.
            if (span.get("vod") and os.environ.get("VQD_REACTION_NEEDS_NAME") == "1"
                    and not _FLAG.search(q.get("verbatimQuote", ""))):
                result["vetoed"].append({"who": span["who"], "quote": q.get("verbatimQuote", ""),
                                         "why": "a watch-party line that names no player or team"})
                continue
            mine = _phrases(q.get("verbatimQuote", ""))
            repeat = next((where for where, other in carried if mine & other), None)
            if repeat:
                result["repeats"].append({"who": span["who"], "quote": q.get("verbatimQuote", ""),
                                          "already": repeat})
                log.info("  repeat dropped (already a card from %s): %s", repeat,
                         q.get("verbatimQuote", "")[:80])
                continue
            if span.get("note"):
                # How the speaker was established, on the card, so George can see it.
                q["panelAnswer"] = {"basis": span["basis"], "vod": span.get("vod"),
                                    "vodAt": span.get("vodAt")}
                q.setdefault("_warnings", []).append(span["note"])
            else:
                q["panelAnswer"] = {"basis": span["basis"], "named": span["named"],
                                    "question": span["question"], "questionAt": span["questionAt"]}
                q.setdefault("_warnings", []).append(
                    f"several speakers: credited because the question at "
                    f"{int(span['questionAt'] // 60)}:{int(span['questionAt'] % 60):02d} names him "
                    f"(\"{span['question'][:90]}\")")
            q["streamTitle"] = title
            q["sourceKind"] = "clip"
            q["clipChannel"] = channel
            q["clipTitle"] = title
            q["clipUrl"] = url
            q["cutAt"] = now
            if uploaded:
                q["clipUploaded"] = uploaded
            q["_warnings"].append(f"from a {channel} video — the credit line shows the upload date")
            kept.append(q)
        payload["quotes"] = kept
        payload["panelDone"] = True
        if span.get("vod"):
            payload["streamSpan"] = {"login": span["who"], "vod": span["vod"], "vodAt": span.get("vodAt")}
        path.write_text(json.dumps(payload, indent=1))
        result["batches"].append(str(path))
        result["cards"] += len(kept)
        log.info("  %s %s-%s: %d card(s)", span["who"], span["answerStart"], span["answerEnd"], len(kept))
    log.info("wrote %d batch(es), %d card(s), %d vetoed, %d repeat(s) dropped", len(result["batches"]),
             result["cards"], len(result["vetoed"]), len(result["repeats"]))
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("url")
    ap.add_argument("--transcript", required=True)
    ap.add_argument("--title", required=True, help="the video's own title")
    ap.add_argument("--channel", required=True, help="the inbox folder, e.g. Sentinels")
    ap.add_argument("--team", default="", help="a team panel: only this team is in the room")
    ap.add_argument("--description-file", default="")
    ap.add_argument("--upload-date", default="", help="YYYYMMDD or YYYY-MM-DD")
    ap.add_argument("--diarization", default="",
                    help="folder of c<N>.json diarized chunks: can only shorten or drop, never credit")
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", default="")
    ap.add_argument("--no-second-pass", action="store_true")
    ap.add_argument("--proposals", default="", help="reuse proposals saved by an earlier run")
    ap.add_argument("--stream", action="store_true",
                    help="also credit stretches found in one streamer's own VOD (stream_match)")
    ap.add_argument("--no-named", action="store_true", help="skip the named-question read")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    sys.path.insert(0, str(WORKER))
    description = Path(args.description_file).read_text() if args.description_file else ""
    result = run(args.url, Path(args.transcript), args.title, args.channel, description,
                 args.upload_date, Path(args.out).parent, team=args.team,
                 diar=Path(args.diarization) if args.diarization else None,
                 second_pass=not args.no_second_pass,
                 proposals_path=Path(args.proposals) if args.proposals else None,
                 stream=args.stream, named=not args.no_named)
    Path(args.out).write_text(json.dumps({"vodUrl": args.url, "batches": result["batches"],
                                          "cards": result["cards"]}, indent=1))
    if args.report:
        Path(args.report).write_text(json.dumps(result, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
