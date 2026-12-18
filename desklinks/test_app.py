"""desk-links: match markets read "Trade on <our team> vs <opponent>:" with no price.

Run: desklinks/.venv/bin/python -m pytest desklinks/test_app.py -q
"""
import importlib.util
import json
import os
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
