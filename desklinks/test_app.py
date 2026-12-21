"""desk-links: match markets read "Trade on <our team> vs <opponent>:" with no price,
news offers, and the cloud desk tools (desk_build, desk_part, desk_photo) on a stub GCS.

Run: desklinks/.venv/bin/python -m pytest desklinks/test_app.py -q
"""
import asyncio
import base64
import importlib.util
import json
import os
import re
import urllib.parse
from pathlib import Path

import pytest

# app.py refuses to start without its endpoint secret; a dummy one is enough here.
os.environ.setdefault("PATH_TOKEN", "test-path-token-" + "x" * 48)
spec = importlib.util.spec_from_file_location("desklinks_app", Path(__file__).with_name("app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

FNS_CARD = '🎙️ FNS 🇨🇦 on boot camp before Kickoff:\n\n"We are going to grind every day this week."\n\n[FNS Stream, Nov 19]'
TARIK_CARD = '🎙️ tarik 🇺🇸 on Masterclass:\n\n"Masterclass are going to be scary this year."\n\n[tarik Stream, Nov 19]'


def event(title, slug, outcomes=("FlyQuest", "Masterclass"), closed=False, start="2026-11-21T00:30:00Z"):
    return {"title": title, "slug": slug, "endDate": "2099-01-01T00:00:00Z", "startTime": start, "volume": 500,
            "markets": [
                {"groupItemTitle": "Map 1 Winner", "sportsMarketType": "child_moneyline",
                 "outcomes": json.dumps(list(outcomes)), "outcomePrices": '["0.5", "0.5"]'},
                {"groupItemTitle": "Match Winner", "sportsMarketType": "moneyline", "closed": closed,
                 "outcomes": json.dumps(list(outcomes)), "outcomePrices": '["0.47", "0.53"]'}]}


KICKOFF = {"title": "Will FNS' stream team qualify for VCT Kickoff 2027?", "slug": "will-fns-stream-team-qualify",
           "endDate": "2099-01-01T00:00:00Z", "volume": 9000,
           "markets": [{"question": "Will FNS' stream team qualify for VCT Kickoff 2027?", "outcomePrices": '["0.32", "0.68"]'}]}
GAME = event("Valorant: FlyQuest vs Masterclass (BO3) - VCT Americas Kickoff: North America Swiss Stage",
             "val-fq-msc-2026-11-20")
LATER = event("Valorant: Masterclass vs Cloud9 (BO3) - VCT Americas Kickoff: North America Swiss Stage",
              "val-msc-c9-2026-11-22", outcomes=("Masterclass", "Cloud9"), start="2026-11-23T00:30:00Z")


@pytest.fixture
def gamma(monkeypatch):
    def load(events):
        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return events
        monkeypatch.setattr(app.requests, "get", lambda *a, **k: R())
        app._markets.update(at=0.0, rows=[])
        return app.open_markets()
    return load


def test_a_match_line_names_our_team_first_and_carries_no_price(gamma):
    rows = gamma([GAME])
    assert rows[0]["teams"] == ["FlyQuest", "Masterclass"]
    # The model wrote a price; the desk replaces the whole line.
    assert app.clean_cta("53% chance Masterclass beats FlyQuest", rows[0], FNS_CARD) == "Trade on Masterclass vs FlyQuest:"


def test_the_team_the_quote_names_goes_first_for_other_speakers(gamma):
    rows = gamma([GAME])
    assert app.match_cta(rows[0], TARIK_CARD) == "Trade on Masterclass vs FlyQuest:"
    assert app.match_cta(rows[0], '🎙️ x on FlyQuest:\n\n"FlyQuest look good."') == "Trade on FlyQuest vs Masterclass:"


def test_a_played_match_is_not_offered(gamma):
    assert gamma([event("Valorant: FlyQuest vs Masterclass (BO3) - X", "s", closed=True)]) == []


def test_the_speakers_next_game_is_the_first_link(gamma, monkeypatch):
    gamma([KICKOFF, LATER, GAME])
    monkeypatch.setattr(app, "ask_model", lambda card, markets: {
        "why": "speaker's team", "markets": [{"market_id": markets[0]["id"], "cta": "32% chance Masterclass qualifies for Kickoff", "tie": "speaker's team"}]})
    out = app.suggest_market(FNS_CARD)
    first = out["choices"][0]
    assert first["cta"] == "Trade on Masterclass vs FlyQuest:"
    assert first["destination"].endswith("/val-fq-msc-2026-11-20")
    assert not any(c["destination"].endswith("/val-msc-c9-2026-11-22") for c in out["choices"])  # only the next game
    assert out["choices"][1]["cta"] == "32% chance Masterclass qualifies for Kickoff:"
    assert not any(ch.isdigit() for ch in first["cta"])


def test_no_game_is_forced_onto_a_speaker_with_no_team(gamma, monkeypatch):
    gamma([GAME])
    monkeypatch.setattr(app, "ask_model", lambda card, markets: {"why": "", "markets": []})
    out = app.suggest_market('🎙️ Sideshow 🇬🇧 on ranked:\n\n"Ranked is cooked."')
    assert all(c["kind"] != "market" for c in out["choices"])


def test_a_non_match_market_keeps_its_line(gamma):
    rows = gamma([KICKOFF])
    assert rows[0]["teams"] == []
    assert app.clean_cta("32% chance Masterclass qualifies for Kickoff", rows[0], FNS_CARD) == \
        "32% chance Masterclass qualifies for Kickoff:"


# ── news offers from Telegram (24 Nov 2026) ─────────────────────────────────
NEWS = "NEW 🚨: FlyQuest 🇺🇸 appoint solada 🇨🇦 to their 2027 VCT roster.\n\n[@Sheep_VALORANT]"


def test_the_link_line_goes_above_the_source_credit():
    assert app.with_link(NEWS, "Trade on FlyQuest vs Masterclass:", "polymarket.com/r/abc") == (
        "NEW 🚨: FlyQuest 🇺🇸 appoint solada 🇨🇦 to their 2027 VCT roster.\n\n"
        "Trade on FlyQuest vs Masterclass: polymarket.com/r/abc\n\n[@Sheep_VALORANT]")
    assert app.with_link("NEW 🚨: no credit line", "Predict roster moves:", "polymarket.com/r/x").endswith(
        "\n\nPredict roster moves: polymarket.com/r/x")


@pytest.fixture
def news(monkeypatch):
    store, mints = {}, []
    monkeypatch.setattr(app, "load_offer", lambda sid: json.loads(store[sid]) if sid in store else None)
    monkeypatch.setattr(app, "save_offer", lambda o: store.__setitem__(o["story_id"], json.dumps(o)))
    monkeypatch.setattr(app, "sent_story", lambda sid: {"id": str(sid), "kind": "SIGNING", "tweet": NEWS} if sid == 1523 else None)
    monkeypatch.setattr(app, "open_markets", lambda: [])
    monkeypatch.setattr(app, "ask_model", lambda text, markets, kind="quote": {"why": kind, "markets": []})

    def mint(dest):
        mints.append(dest)
        return {"short_link": f"https://polymarket.com/r/k{len(mints)}"}
    monkeypatch.setattr(app, "create_link", mint)
    return store, mints


def test_a_news_offer_is_made_once_per_sent_story_with_the_news_prompt(news):
    store, _ = news
    first = app.make_offer(1523)
    assert first["why"] == "news"
    assert [b["text"] for b in first["buttons"]] == ["Predict roster moves", "Trade on everything VALORANT"]
    assert all(len(b["data"].encode()) <= 64 for b in first["buttons"])
    again = app.make_offer(1523)
    assert again["buttons"] == first["buttons"]
    with pytest.raises(LookupError):
        app.make_offer(999)


def test_a_pick_mints_once_and_a_second_tap_returns_the_same_link(news):
    store, mints = news
    data = app.make_offer(1523)["buttons"][0]["data"]
    sid, i, nonce = data.split(":")[1:]
    a = app.make_pick(int(sid), int(i), nonce)
    b = app.make_pick(int(sid), int(i), nonce)
    assert a["short_link"] == b["short_link"] == "polymarket.com/r/k1"
    assert mints == ["https://polymarket.com/esports/valorant/props"]
    assert "Predict roster moves: polymarket.com/r/k1\n\n[@Sheep_VALORANT]" in a["post"]
    with pytest.raises(PermissionError):
        app.make_pick(int(sid), int(i), "0" * 12)


def test_roster_news_offers_the_roster_line_first(news, monkeypatch):
    monkeypatch.setattr(app, "sent_story", lambda sid: {"id": str(sid), "kind": "LFT", "tweet":
                        "SOURCES 🚨: FULL SENSE 🇹🇭 have reportedly allowed FrosT 🇺🇸 to look for new opportunities.\n\n[@x]"})
    assert app.make_offer(77)["buttons"][0]["text"] == "Predict roster moves"


# ── the 28 Nov streamers (7 Dec 2026): each card links its speaker's own team ──
TEAM_WINS = ["Sentinels", "100 Thieves", "Karmine Corp", "NRG"]


@pytest.mark.parametrize("byline, team", [
    # canezerra, OXY, N4RRATE and the sentinels channel as the deck wrote them, 28 Nov - 7 Dec
    ("🎙️ canezerra 🇺🇸 on when Killjoy becomes viable again:", "Sentinels"),
    ("🎙️ OXY 🇺🇸 on Human and G2's ceiling:", "Sentinels"),
    ("🎙️ keiko 🇬🇧 on his first week:", "Sentinels"),
    ("🎙️ bang 🇺🇸 on his first week:", "100 Thieves"),
    ("🎙️ Asuna 🇺🇸 on his first week:", "100 Thieves"),
    ("🎙️ N4RRATE 🇺🇸 on nitro in an all-time five:", "Karmine Corp"),
    ("🎙️ zekken 🇺🇸 on his first week:", "NRG"),
    ("🎙️ sentinels on zekken most likely heading to NRG:", "Sentinels"),
])
def test_a_28_nov_streamer_links_his_own_team_and_no_other(byline, team):
    card = f'{byline}\n\n"Ranked is cooked."'
    wins = [t for t in TEAM_WINS
            if app.tied("", card, {"title": f"Will {t} win a VALORANT international in 2027?", "outcomes": []})]
    assert wins == [team]


# ── the cloud desk (21 Dec 2026): desk_build, desk_part and desk_photo ─────────
# GCS is a dict here. The fake session answers the way the JSON API does (checked on
# 21 Dec against the public deck object): 206 with "Content-Range: bytes a-b/size"
# for a range, 416 past the end, 404 for a missing object.
BID = "20261222-071503"
GCS = f"https://storage.googleapis.com/storage/v1/b/{app.DESK_BUCKET}/o/"


class GcsReply:
    def __init__(self, status, content=b"", headers=None):
        self.status_code, self.content, self.headers = status, content, headers or {}


@pytest.fixture
def desk(monkeypatch):
    store, reads, opts = {}, [], {"ignore_range": False, "status": None}

    class Session:
        def get(self, url, params=None, headers=None, timeout=None):
            assert url.startswith(GCS) and params == {"alt": "media"} and timeout
            assert headers["Authorization"] == "Bearer test-token"
            name = urllib.parse.unquote(url[len(GCS):])
            reads.append((name, headers.get("Range")))
            if opts["status"]:
                return GcsReply(opts["status"], b"<html>store error</html>")
            if name not in store:
                return GcsReply(404, b"No such object")
            body = store[name]
            rng = headers.get("Range")
            if rng and not opts["ignore_range"]:
                a, b = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", rng).groups())
                if a >= len(body):
                    return GcsReply(416, b"", {"Content-Range": f"bytes */{len(body)}"})
                cut = body[a:b + 1]
                return GcsReply(206, cut, {"Content-Range": f"bytes {a}-{a + len(cut) - 1}/{len(body)}"})
            return GcsReply(200, body)

    monkeypatch.setattr(app, "_gcs_token", lambda: "test-token")
    monkeypatch.setattr(app, "_desk_session", lambda: Session())
    app._builds.clear()
    yield store, reads, opts
    app._builds.clear()


PACK0 = bytes(range(256)) * 40          # 10,240 bytes
PACK1 = b"\xff\xd8" + b"\x01" * 3000 + b"\xff\xd9"


def put_build(store, build_id=BID, parts=None, packs=None, live=True, **extra):
    parts = parts if parts is not None else [
        [{"n": 1, "text": '🎙️ FNS 🇨🇦 on boot camp:\n\n"We grind."', "images": [
            {"path": "img/p1222-00.jpg", "offset": 0, "bytes": 1000, "pack": len(PACK0)}]}],
        [{"n": 2, "text": "two"}, {"n": 3, "text": "three"}]]
    packs = packs if packs is not None else {"p1222-00.jpg": PACK0, "p1222-01.jpg": PACK1}
    index = {"build_id": build_id, "date": "2026-12-22", "deck_date": "Monday 22 December 2026",
             "fingerprint": "fp", "built_at": "2026-12-22T07:00:00Z", "made_at": "2026-12-22T07:15:03Z",
             "kind": "morning", "since": None, "new": [], "cards": sum(map(len, parts)), "youtube": 0,
             "parts": len(parts), "packs": [{"name": k, "bytes": len(v)} for k, v in packs.items()], **extra}
    store[f"desk/builds/{build_id}/build.json"] = json.dumps(index).encode()
    for i, rows in enumerate(parts):
        store[f"desk/builds/{build_id}/cards-{i}.json"] = json.dumps(rows, ensure_ascii=False).encode()
    for k, v in packs.items():
        store[f"desk/builds/{build_id}/img/{k}"] = v
    if live:
        store["desk/live.json"] = json.dumps(index).encode()
    return index


def answer(res):
    """What the page reads as payload: the one text block, parsed (no structuredContent)."""
    assert not res.is_error and res.structured_content is None and len(res.content) == 1
    return json.loads(res.content[0].text)


def test_desk_build_is_null_before_the_first_build(desk):
    assert answer(app.desk_build()) == {"build_id": None}


def test_desk_build_returns_live_json_as_written(desk):
    store, reads, _ = desk
    index = put_build(store)
    assert answer(app.desk_build()) == index
    assert reads == [("desk/live.json", None)]


def test_a_broken_live_json_is_a_short_tool_error(desk):
    store, _, _ = desk
    for bad in (b"{not json", b"[]", b'{"build_id": "today"}', b'{"build_id": null}'):
        store["desk/live.json"] = bad
        with pytest.raises(app.ToolError, match="^the live build is unreadable$"):
            app.desk_build()


def test_desk_part_returns_one_slice_of_cards_in_order(desk):
    store, _, _ = desk
    put_build(store)
    first = answer(app.desk_part(BID, 0))
    assert first["build_id"] == BID and first["part"] == 0
    assert first["cards"][0]["text"].startswith("🎙️ FNS 🇨🇦")
    assert [c["n"] for c in answer(app.desk_part(BID, 1))["cards"]] == [2, 3]


def test_desk_part_answer_is_compact_utf8_json(desk):
    store, _, _ = desk
    put_build(store)
    text = app.desk_part(BID, 0).content[0].text
    assert "🇨🇦" in text and "\\u" not in text
    assert text == json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))


@pytest.mark.parametrize("build_id", [
    "2026122-071503", "20261222-0715033", "20261222_071503", f"{BID}\n", f" {BID}", "２０２６１２２２-０７１５０３",
    f"{BID}/../../live.json", "../desk/live.json", "", None, 20261222071503, ["20261222-071503"]])
def test_desk_part_refuses_a_bad_build_id_without_reading_anything(desk, build_id):
    store, reads, _ = desk
    put_build(store)
    with pytest.raises(app.ToolError, match="^build_id must look like 20261222-071503$"):
        app.desk_part(build_id, 0)
    assert reads == []


@pytest.mark.parametrize("part", [-1, True, False, "0", "1", 1.0, None, [0]])
def test_desk_part_refuses_a_part_that_is_not_a_whole_number(desk, part):
    store, reads, _ = desk
    put_build(store)
    with pytest.raises(app.ToolError, match="^part must be a whole number, 0 or more$"):
        app.desk_part(BID, part)
    assert reads == []


def test_desk_part_refuses_a_part_past_the_builds_parts(desk):
    store, _, _ = desk
    put_build(store)
    with pytest.raises(app.ToolError, match=f"^build {BID} has parts 0 to 1$"):
        app.desk_part(BID, 2)


def test_an_unknown_build_or_a_missing_part_is_a_tool_error(desk):
    store, _, _ = desk
    with pytest.raises(app.ToolError, match=f"^there is no desk build {BID}$"):
        app.desk_part(BID, 0)
    put_build(store)
    del store[f"desk/builds/{BID}/cards-1.json"]
    with pytest.raises(app.ToolError, match=f"^part 1 of build {BID} is missing$"):
        app.desk_part(BID, 1)
    store[f"desk/builds/{BID}/cards-1.json"] = b'{"cards": []}'
    with pytest.raises(app.ToolError, match=f"^part 1 of build {BID} is unreadable$"):
        app.desk_part(BID, 1)


@pytest.mark.parametrize("index", [
    {"build_id": "20261221-071503", "parts": 1, "packs": []},           # another build's index
    {"build_id": BID, "parts": "2", "packs": []},
    {"build_id": BID, "parts": True, "packs": []},
    {"build_id": BID, "parts": 2, "packs": {"p1222-00.jpg": 10}},
    {"build_id": BID, "parts": 2, "packs": [{"name": "../live.json", "bytes": 10}]},
    {"build_id": BID, "parts": 2, "packs": [{"name": "img/p1222-00.jpg", "bytes": 10}]},
    {"build_id": BID, "parts": 2, "packs": [{"name": "p1222-00.jpg", "bytes": "10"}]},
    {"build_id": BID, "parts": 2, "packs": [{"name": "p1222-00.jpg"}]},
])
def test_a_build_json_off_the_contract_is_unreadable(desk, index):
    store, _, _ = desk
    put_build(store)
    store[f"desk/builds/{BID}/build.json"] = json.dumps(index).encode()
    with pytest.raises(app.ToolError, match=f"^build {BID} is unreadable$"):
        app.desk_part(BID, 0)


def test_the_contract_example_build_json_is_read(desk):
    store, _, _ = desk
    doc = (Path(__file__).resolve().parents[1] / "docs" / "cloud-desk.md").read_text()
    example = json.loads(re.search(r"```json\n(.*?)```", doc, re.S)[1])
    store[f"desk/builds/{example['build_id']}/build.json"] = json.dumps(example).encode()
    assert app._build_index(example["build_id"]) == {"parts": 5, "packs": {"p1222-00.jpg": 4012345}}


def test_build_json_is_kept_a_few_minutes_then_read_again(desk, monkeypatch):
    store, reads, _ = desk
    put_build(store)
    app.desk_part(BID, 0)
    app.desk_part(BID, 1)
    app.desk_photo(BID, "p1222-00.jpg", 0, 10)
    assert [n for n, _ in reads].count(f"desk/builds/{BID}/build.json") == 1
    monkeypatch.setattr(app, "BUILD_TTL", 0.0)
    app.desk_part(BID, 0)
    assert [n for n, _ in reads].count(f"desk/builds/{BID}/build.json") == 2


def test_desk_photo_is_a_ranged_read_returned_as_standard_base64(desk):
    store, reads, _ = desk
    put_build(store)
    out = answer(app.desk_photo(BID, "p1222-00.jpg", 250, 1000))
    assert {k: out[k] for k in ("build_id", "name", "offset", "bytes")} == \
        {"build_id": BID, "name": "p1222-00.jpg", "offset": 250, "bytes": 1000}
    assert base64.b64decode(out["data"], validate=True) == PACK0[250:1250]
    assert reads[-1] == (f"desk/builds/{BID}/img/p1222-00.jpg", "bytes=250-1249")
    whole = answer(app.desk_photo(BID, "p1222-01.jpg", 0, len(PACK1)))
    assert base64.b64decode(whole["data"]) == PACK1


@pytest.mark.parametrize("name, offset, nbytes, message", [
    ("p1222-02.jpg", 0, 10, f"^build {BID} has no photo pack by that name$"),
    ("../live.json", 0, 10, "^name must be a photo pack's file name, like p1222-00.jpg$"),
    ("img/p1222-00.jpg", 0, 10, "^name must be a photo pack's file name, like p1222-00.jpg$"),
    ("p1222-00.jpg\n", 0, 10, "^name must be a photo pack's file name, like p1222-00.jpg$"),
    (None, 0, 10, "^name must be a photo pack's file name, like p1222-00.jpg$"),
    ("p1222-00.jpg", -1, 10, "^offset must be a whole number, 0 or more$"),
    ("p1222-00.jpg", "0", 10, "^offset must be a whole number, 0 or more$"),
    ("p1222-00.jpg", 0.0, 10, "^offset must be a whole number, 0 or more$"),
    ("p1222-00.jpg", 0, 0, "^bytes must be a whole number from 1 to 2,000,000$"),
    ("p1222-00.jpg", 0, 2_000_001, "^bytes must be a whole number from 1 to 2,000,000$"),
    ("p1222-00.jpg", 0, True, "^bytes must be a whole number from 1 to 2,000,000$"),
    ("p1222-00.jpg", 10_000, 241, r"^that slice runs past the end of the pack \(10,240 bytes\)$"),
    ("p1222-00.jpg", 10_240, 1, r"^that slice runs past the end of the pack \(10,240 bytes\)$"),
])
def test_desk_photo_validates_every_input(desk, name, offset, nbytes, message):
    store, reads, _ = desk
    put_build(store)
    with pytest.raises(app.ToolError, match=message):
        app.desk_photo(BID, name, offset, nbytes)
    # Nothing but the build's own index was read: no pack and no caller path.
    assert all(n == f"desk/builds/{BID}/build.json" for n, _ in reads)


def test_desk_photo_takes_the_last_byte_and_a_two_megabyte_slice(desk):
    store, _, _ = desk
    big = os.urandom(2_500_000)
    put_build(store, packs={"p1222-00.jpg": PACK0, "p1222-03.jpg": big})
    assert base64.b64decode(answer(app.desk_photo(BID, "p1222-00.jpg", 10_239, 1))["data"]) == PACK0[-1:]
    assert base64.b64decode(answer(app.desk_photo(BID, "p1222-03.jpg", 500_000, 2_000_000))["data"]) == big[500_000:]


def test_desk_photo_refuses_a_pack_that_does_not_match_its_build(desk):
    store, _, _ = desk
    put_build(store)
    store[f"desk/builds/{BID}/img/p1222-00.jpg"] = PACK0[:5000]          # shorter than build.json says
    with pytest.raises(app.ToolError, match="^that photo pack is shorter than its build says$"):
        app.desk_photo(BID, "p1222-00.jpg", 6000, 10)
    with pytest.raises(app.ToolError, match="^that photo pack does not match its build$"):
        app.desk_photo(BID, "p1222-00.jpg", 4990, 20)                  # a short 206
    with pytest.raises(app.ToolError, match="^that photo pack does not match its build$"):
        app.desk_photo(BID, "p1222-00.jpg", 0, 10)                     # right length, wrong pack size
    del store[f"desk/builds/{BID}/img/p1222-00.jpg"]
    with pytest.raises(app.ToolError, match=f"^that photo pack is missing from build {BID}$"):
        app.desk_photo(BID, "p1222-00.jpg", 0, 10)


def test_desk_photo_cuts_the_slice_when_the_store_ignores_the_range(desk):
    store, _, opts = desk
    put_build(store)
    opts["ignore_range"] = True
    assert base64.b64decode(answer(app.desk_photo(BID, "p1222-00.jpg", 100, 50))["data"]) == PACK0[100:150]
    store[f"desk/builds/{BID}/img/p1222-00.jpg"] = PACK0 + b"x"         # whole pack of the wrong size
    with pytest.raises(app.ToolError, match="^that photo pack does not match its build$"):
        app.desk_photo(BID, "p1222-00.jpg", 100, 50)


def test_a_store_failure_never_reaches_the_caller(desk, monkeypatch):
    store, _, opts = desk
    put_build(store)
    for status in (403, 500, 503):
        opts["status"] = status
        with pytest.raises(app.ToolError, match="^the desk store did not answer, try again$"):
            app.desk_build()

    def down():
        raise app.requests.ConnectionError("metadata server unreachable")
    opts["status"] = None
    monkeypatch.setattr(app, "_gcs_token", down)
    with pytest.raises(app.ToolError, match="^the desk store did not answer, try again$"):
        app.desk_part(BID, 0)


def test_desk_reads_stay_inside_the_live_pointer_and_the_builds_own_folder(desk):
    store, reads, _ = desk
    put_build(store)
    put_build(store, build_id="20261221-071000", live=False)
    app.desk_build()
    for bid in (BID, "20261221-071000"):
        app.desk_part(bid, 1)
        app.desk_photo(bid, "p1222-01.jpg", 2, 3)
    assert reads and all(n == "desk/live.json" or re.fullmatch(r"desk/builds/\d{8}-\d{6}/(build\.json|cards-\d+\.json|img/p\d{4}-\d{2}\.jpg)", n)
                         for n, _ in reads)


# ── over MCP: the five tools, their hints and schemas, and the errors the page sees ──
def mcp_tools():
    return {t.name: t for t in asyncio.run(app.server.list_tools())}


def test_the_connector_lists_its_two_old_tools_unchanged_and_the_three_desk_tools():
    tools = mcp_tools()
    assert set(tools) == {"suggest_market", "mint_link", "desk_build", "desk_part", "desk_photo"}
    assert tools["suggest_market"].annotations.read_only_hint is True
    assert tools["mint_link"].annotations.read_only_hint is False
    assert tools["suggest_market"].input_schema["required"] == ["text"]
    assert tools["mint_link"].input_schema["required"] == ["destination"]
    assert tools["suggest_market"].output_schema and tools["mint_link"].output_schema
    for name in ("desk_build", "desk_part", "desk_photo"):
        hints = tools[name].annotations
        assert hints.read_only_hint is True and hints.destructive_hint is False and hints.open_world_hint is False
        assert tools[name].output_schema is None       # payload is the text block
    assert tools["desk_build"].input_schema.get("required", []) == []
    assert tools["desk_part"].input_schema["required"] == ["build_id", "part"]
    assert tools["desk_photo"].input_schema["required"] == ["build_id", "name", "offset", "bytes"]
    props = tools["desk_photo"].input_schema["properties"]
    assert props["build_id"]["type"] == "string" and props["build_id"]["pattern"] == "^[0-9]{8}-[0-9]{6}$"
    assert (props["offset"]["type"], props["bytes"]["type"], props["bytes"]["maximum"]) == ("integer", "integer", 2_000_000)


def test_desk_tools_over_mcp_answer_with_the_contract_shapes(desk):
    store, _, _ = desk
    put_build(store)
    call = lambda name, args: asyncio.run(app.server.call_tool(name, args))  # noqa: E731
    assert answer(call("desk_build", {}))["build_id"] == BID
    assert set(answer(call("desk_part", {"build_id": BID, "part": 1}))) == {"build_id", "part", "cards"}
    out = answer(call("desk_photo", {"build_id": BID, "name": "p1222-01.jpg", "offset": 0, "bytes": 2}))
    assert set(out) == {"build_id", "name", "offset", "bytes", "data"} and base64.b64decode(out["data"]) == b"\xff\xd8"


def test_desk_tool_errors_over_mcp_are_short_sentences(desk):
    store, _, _ = desk
    put_build(store)
    for name, args, msg in [
        ("desk_part", {"build_id": "latest", "part": 0}, "build_id must look like 20261222-071503"),
        ("desk_part", {"build_id": BID, "part": "1"}, "part must be a whole number, 0 or more"),
        ("desk_part", {"build_id": BID, "part": 9}, f"build {BID} has parts 0 to 1"),
        ("desk_photo", {"build_id": BID, "name": "live.json", "offset": 0, "bytes": 1}, f"build {BID} has no photo pack by that name"),
    ]:
        with pytest.raises(app.ToolError) as err:
            asyncio.run(app.server.call_tool(name, args))
        assert str(err.value) == f"Error executing tool {name}: {msg}"
