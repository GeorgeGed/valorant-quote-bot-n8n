"""The deck build hands the voice check the real transcripts, not the card batches.

Until 19 September enrich_cards received only c-*.json batches, found no transcript words in them and printed
"voice attribution is OFF" on every Twitch deck. The check holds a card whose words may be a guest's or a
caster's; switched off, it held nothing, which is how wrong bylines ship.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import live_watch as lw  # noqa: E402


def test_enrich_gets_each_batchs_transcript(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    batch = work / "c-hiko-2877624256.json"
    batch.write_text("{}")
    transcript = work / "n-hiko-2877624256.json"
    transcript.write_text('{"vodUrl": "https://www.twitch.tv/videos/2877624256", "words": [{"w": "hi"}]}')
    lonely = work / "c-trent-1.json"          # no transcript on disk: nothing invented for it
    lonely.write_text("{}")
    monkeypatch.setattr(lw, "WORK_DIR", work)
    monkeypatch.setattr(lw, "DECK_DIR", tmp_path / "decks")
    monkeypatch.setenv("HOME", str(tmp_path))
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        out = Path(cmd[cmd.index("--out") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text('<div data-review-card="1" class="card"></div>' if out.suffix == ".html" else "{}")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(lw.subprocess, "run", fake_run)
    lw.build_deck("sep19", [batch, lonely])

    enrich = next(c for c in calls if c[1].endswith("enrich_cards.py"))
    given = enrich[enrich.index("--transcripts") + 1:]
    assert str(transcript) in given
    assert not any(Path(g).name.startswith("n-trent") for g in given)
