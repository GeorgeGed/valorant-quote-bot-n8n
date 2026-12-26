"""board/build_desk.py: the build a Quote Desk page says it was made from (docs/cloud-desk.md).

Every test builds into its own tmp board home; none reads or writes ~/quote-board."""
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CARD = {"n": 1, "id": "a1", "speaker": "zikzlol", "text": '🎙️ zikz on a take:\n\n"one two three four"',
        "at": 10, "vod": "https://www.twitch.tv/videos/1", "vodSeconds": 0, "voiceHold": False,
        "standalone": "stands_alone", "notes": [], "fit": 1, "alive": True, "date": "2026-12-20",
        "thumbs": [], "images": [{"path": "img/p1221-00.jpg", "bytes": 10, "offset": 0, "pack": 10}],
        "key": "1-abc", "src": "1", "pos": 1}
LATEST = {"date": "2026-12-21", "fingerprint": "dec21.html:196088479:174fc4", "built_at": "2026-12-21T05:30:20+00:00",
          "cards": 243}
CLOUD = {"build_id": "20261222-071503", "date": "2026-12-22", "deck_date": "Tuesday 22 December 2026",
         "fingerprint": "dec22.html:1:bbb", "built_at": "2026-12-22T05:30:00+00:00",
         "made_at": "2026-12-22T07:15:03Z", "kind": "morning", "since": None, "new": [], "cards": 251,
         "youtube": 10, "parts": 5, "packs": [{"name": "p1222-00.jpg", "bytes": 4012345}]}


@pytest.fixture
def home(tmp_path):
    (tmp_path / "desk-data.json").write_text(json.dumps([CARD]))
    (tmp_path / "deck_date.txt").write_text("Monday 21 December 2026")
    (tmp_path / "latest.json").write_text(json.dumps(LATEST))
    return tmp_path


def built_page(home, monkeypatch) -> str:
    """Build the page from `home`, with a fresh module that reads QUOTE_BOARD_HOME at import."""
    monkeypatch.setenv("QUOTE_BOARD_HOME", str(home))
    spec = importlib.util.spec_from_file_location("build_desk_under_test", Path(__file__).with_name("build_desk.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.build()
    page = (home / "pub" / "quote-desk.html").read_text()
    assert page in (home / "pub" / "preview.html").read_text()
    return page


def embedded(page: str) -> dict:
    lines = re.findall(r"^const BUILD = (.*);$", page, re.M)
    assert len(lines) == 1, "the page carries exactly one BUILD"
    return json.loads(lines[0])


def test_a_mac_page_takes_the_deck_from_latest_json(home, monkeypatch):
    page = built_page(home, monkeypatch)
    assert embedded(page) == {"build_id": None, "date": "2026-12-21", "fingerprint": "dec21.html:196088479:174fc4",
                              "built_at": "2026-12-21T05:30:20+00:00", "made_at": None}
    assert "__BUILD__" not in page


def test_a_cloud_page_takes_its_build_from_build_json(home, monkeypatch):
    (home / "build.json").write_text(json.dumps(CLOUD))
    # build.json wins over latest.json, and only its five fields ride along (no parts, packs, cards).
    assert embedded(built_page(home, monkeypatch)) == {
        "build_id": "20261222-071503", "date": "2026-12-22", "fingerprint": "dec22.html:1:bbb",
        "built_at": "2026-12-22T05:30:00+00:00", "made_at": "2026-12-22T07:15:03Z"}


def test_a_page_with_neither_file_does_not_know_its_build(home, monkeypatch):
    (home / "latest.json").unlink()
    assert embedded(built_page(home, monkeypatch)) == {
        "build_id": None, "date": None, "fingerprint": None, "built_at": None, "made_at": None}


def test_an_unreadable_build_json_falls_back_to_latest_json(home, monkeypatch, capsys):
    (home / "build.json").write_text('{"build_id": "2026')
    got = embedded(built_page(home, monkeypatch))
    assert got["date"] == "2026-12-21" and got["built_at"] == "2026-12-21T05:30:20+00:00" and got["build_id"] is None
    assert "build.json unreadable" in capsys.readouterr().out


def test_a_field_that_is_not_a_string_is_left_out(home, monkeypatch):
    (home / "build.json").write_text(json.dumps({**CLOUD, "made_at": 20261222, "build_id": ""}))
    got = embedded(built_page(home, monkeypatch))
    assert got["build_id"] is None and got["made_at"] is None and got["date"] == "2026-12-22"


def test_the_build_cannot_close_the_script_and_card_text_is_not_a_placeholder(home, monkeypatch):
    (home / "build.json").write_text(json.dumps({**CLOUD, "fingerprint": "x</script><b>"}))
    (home / "desk-data.json").write_text(json.dumps([{**CARD, "text": '"__BUILD__ is a word here, x y"'}]))
    page = built_page(home, monkeypatch)
    assert embedded(page)["fingerprint"] == "x</script><b>"
    assert "x</script>" not in page
    assert '"__BUILD__ is a word here' in page.split("const DESKS = ", 1)[1].split("\n", 1)[0]


def test_the_cloud_line_and_its_button_ship_hidden_and_take_text_only(home, monkeypatch):
    page = built_page(home, monkeypatch)
    assert ('<div class="cloudbar"><p class="cloudline" id="cloudline" role="status" hidden></p>'
            '<button type="button" class="pt-btn pt-btn-outline" id="cloudask" hidden>Load newest cards</button></div>') in page
    cloud = page.split("// ── the cloud desk", 1)[1].split('document.body.dataset.notes = "off";', 1)[0]
    assert "cloudLine(" in cloud and "could not load: " in cloud
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", cloud)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_script_parses(home, monkeypatch, tmp_path):
    (home / "build.json").write_text(json.dumps(CLOUD))
    scripts = re.findall(r"<script>(.*?)</script>", built_page(home, monkeypatch), re.S)
    assert len(scripts) == 1
    js = tmp_path / "page.js"
    js.write_text(scripts[0])
    run = subprocess.run([shutil.which("node"), "--check", str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr


# George, 26 Dec 2026: "what happened to the rest of the quotes being added like they usually are as an
# option? ... why are there only 8 quotes?"
FOLDS = r"""
const listeners = {};
globalThis.HTMLDetailsElement = class {};
globalThis.document = { addEventListener: (k, f) => { listeners[k] = f; } };
const esc = (x) => String(x), card = (c) => "#" + c.n;
let CARDS = [];
%s
const kept = (n, note) => ({ n, speaker: "tarik", standalone: "stands_alone", notes: [note] });
const page = (today) => [...Array(today).keys()].map((i) => ({ n: i + 1, speaker: "s" + i, standalone: "stands_alone", notes: [] }))
  .concat([kept(901, "YouTube card kept from the 2026-12-20 deck"), kept(902, "Top-up card kept from the 2026-12-25 top-up"),
           kept(903, "Card kept from the 2026-12-21 deck: a card you have not used stays"), { ...kept(904, "a note"), carried: "2026-12-21" }]);
const earlier = (today) => { CARDS = page(today); return bestOrder(CARDS, true).folds.find((f) => f.id === "earlier"); };
const isOpen = (f) => /^<details class="fold" data-fold="earlier" open>/.test(fold(f));
const click = (open) => { const d = new HTMLDetailsElement(); Object.assign(d, { open, classList: { contains: () => true }, dataset: { fold: "earlier" } });
  listeners.toggle({ target: d }); };
const out = { quiet: isOpen(earlier(7)), ids: earlier(7).cards.map((c) => c.n), busy: isOpen(earlier(25)), main: bestOrder(CARDS, true).main.length };
click(false); out.closedByHim = isOpen(earlier(7));
click(true); out.openedByHim = isOpen(earlier(25));
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_earlier_days_stands_open_on_a_quiet_day_and_stays_as_he_leaves_it(home, monkeypatch, tmp_path):
    page = built_page(home, monkeypatch)
    order = page[page.index("const CAP = 10;"):page.index("function view(usedNow)")]
    folds = page[page.index("const openFolds = "):page.index("function render() {")]
    js = tmp_path / "folds.js"
    js.write_text(FOLDS % (order + folds))
    run = subprocess.run([shutil.which("node"), str(js)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == {"quiet": True, "ids": [901, 902, 903, 904], "busy": False, "main": 25,
                                      "closedByHim": False, "openedByHim": True}
