#!/usr/bin/env python3
"""Apply confirmed name repairs to the VALORANT cards on disk.

    python board/apply_names.py repairs.json

repairs.json is a list of {"n": 24, "was": "Terka", "now": "Derke", "flag": "🇫🇮"}.
The flag goes on the first mention only, and only if that card has not already
flagged the person. Use "flag": "" when the nationality is not confirmed.
"""
import json, os, re, sys
from pathlib import Path

FLAG = r"[\U0001F1E6-\U0001F1FF]{2}"
path = Path(os.environ.get("QUOTE_BOARD_HOME", str(Path.home() / "quote-board"))) / "desk-data.json"
cards = {c["n"]: c for c in json.loads(path.read_text())}
for r in json.loads(Path(sys.argv[1]).read_text()):
    c = cards.get(r["n"])
    if not c:
        continue
    was, now, flag = r["was"], r["now"], r.get("flag", "")
    done = bool(re.search(rf"(?<!\w){re.escape(now)}(?!\w)\s*{FLAG}", c["text"]))
    def sub(m):
        global done
        if flag and not done:
            done = True
            return f"{now} {flag}"
        return now if not m.group(1) else f"{now}{m.group(1)}"
    c["text"], hits = re.subn(rf"(?<!\w){re.escape(was)}(?!\w)(\s*{FLAG})?", sub, c["text"])
    if hits:
        c["notes"] = [n for n in c["notes"] if not n.startswith(f"'{was}' is not in roster")]
        c["notes"].append(f"name repaired: {was} → {now}, confirmed on Liquipedia")
        print(f"#{r['n']}: {was} -> {now} x{hits}")
path.write_text(json.dumps(list(cards.values())))
# A YouTube card stays on the desk for days (refresh.py's carry folder). Repair the kept copy too,
# or tomorrow's page brings the misheard name back.
carry = path.parent / "carry"
for c in cards.values():
    kept = carry / f"{c.get('id')}.json"
    if c.get("id") and kept.is_file():
        row = json.loads(kept.read_text())
        if row.get("text") != c["text"]:
            # Not the "YouTube card kept from ..." or "Top-up card kept from ..." note: refresh.py
            # adds it fresh each morning, so writing it back stacked one more copy on the card
            # every day it was carried.
            row["text"] = c["text"]
            row["notes"] = [n for n in c["notes"]
                            if not (isinstance(n, str)
                                    and n.startswith(("YouTube card kept from", "Top-up card kept from")))]
            kept.write_text(json.dumps(row))
