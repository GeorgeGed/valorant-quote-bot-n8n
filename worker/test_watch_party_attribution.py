"""The broadcast is not the streamer, and the deck must not re-crop.

Two defects the editor found in the Sep 5 deck:

    "some of them did include quotes from the broadcast, not from the
     streamer, particularly with sliggy"
    "some images were also not centred"

ATTRIBUTION. Both sliggy VODs were titled #VCTWatchParty, so the audio carries
the official cast alongside the streamer. Ten of sixteen cards were the
broadcast — casters, and one 100T player in a post-match interview whose "the
only secret is slow and steady improvement and that's what WE show this year"
was bylined to sliggy. Every existing pattern scored ZERO on all ten, because
they look for play-by-play callouts and this is polished studio analysis: the
tells are register, not vocabulary.

Putting a caster's words in a streamer's mouth is the worst error this desk
can make, so on a watch party the burden of proof inverts — a card needs
positive evidence the streamer is speaking, not merely an absence of caster
tells.

The 55-second context window then produced a second bug: it can contain sliggy
asking chat a question AND the desk handing off to an interview. A handoff
overrides any streamer signal in the same window.

IMAGES. Every image on disk is already exactly 5:7, placed deliberately by
hermes_images/crop.py using edge energy and headroom (measured: median centre
of mass 0.479, one image in sixty more than 12% off). The deck's CSS then
applied `object-fit: cover` — a second, blind, centred crop on top of the
first. `contain` shows the cropper's output as saved.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))

from attribution import (  # noqa: E402
    is_watch_party,
    voice_is_uncertain,
)
import enrich_cards  # noqa: E402
import render_deck  # noqa: E402

WATCH_PARTY = "NRG vs 100T | VCT Americas Stage 2 - Playoffs #VCTWatchParty"
OWN_STREAM = "ranked grind w/ the boys !socials"


@pytest.fixture(autouse=True)
def _isolate_liquipedia_name_check(monkeypatch):
    """This attribution file never reaches the live name source."""

    class Verifier:
        index = {"source": "https://liquipedia.net/valorant/Portal:Players"}

        def __init__(self, *_args, **_kwargs):
            pass

        def resolve(self, name):
            return {
                "verified": True,
                "canonical": name,
                "basis": "fixture",
                "url": self.index["source"],
            }

    monkeypatch.setattr(enrich_cards, "load_or_refresh", lambda *_a, **_k: Verifier.index)
    monkeypatch.setattr(enrich_cards, "LiquipediaNameVerifier", Verifier)


# ------------------------------------------------------- watch-party detection

@pytest.mark.parametrize("title", [
    "NRG vs 100T | VCT Americas Stage 2 - Playoffs #VCTWatchParty | !patreon",
    "NS vs GE | VCT Pacific Stage 2 - Playoffs #VCTWatchParty",
    "watch party with chat",
    "co-stream | VCT Champions",
    "watching the VCT playoffs",
])
def test_a_broadcast_vod_is_recognised(title):
    assert is_watch_party(title)


@pytest.mark.parametrize("title", [
    "ranked grind w/ the boys !socials",
    "FINALLY BACK HOME!!! *LIFE UPDATES*",
    "radiant ranked",
    "",
])
def test_an_ordinary_stream_is_not_a_watch_party(title):
    assert not is_watch_party(title)


# --------------------------------------------- the ten that reached the editor

LEAKED = [
    pytest.param("Every round is a war when you're facing NRG. Any comeback "
                 "is a possibility.", id="caster-hype"),
    pytest.param("It would be unthinkable to not see G2 in a finals in "
                 "America's. They have been that staple team",
                 id="unthinkable"),
    pytest.param("So impressive too is that they have not been caught up in "
                 "the moment.", id="so-impressive"),
    pytest.param("He's the player of the moment right now. No one can, like, "
                 "disagree with that.", id="player-of-the-moment"),
    pytest.param("100 Thieves play some of the best post plants in our league. "
                 "I think that was really evident in the series you guys played",
                 id="our-league-you-guys"),
    pytest.param("Asuna, who came up during the double duelist meta in 2020. "
                 "Now in his seventh year of VALORANT as a pro for 100 Thieves, "
                 "peaking once again.", id="asuna-caster-career-narration"),
]


@pytest.mark.parametrize("quote", LEAKED)
def test_broadcast_analysis_is_held_on_a_watch_party(quote):
    uncertain, why = voice_is_uncertain(quote, WATCH_PARTY)
    assert uncertain, "this was published under the streamer's byline"
    assert "voice unverified" in why


def test_a_handoff_beats_a_nearby_streamer_signal():
    """THE subtle one: 55 seconds holds both voices.

    sliggy says "Chat, what's 100 fees?" and moments later the desk sends it
    to a post-match interview. The streamer signal is real but belongs to a
    different speaker, and the quote that followed was a 100T player's.
    """
    context = ("They look really good. Chat, what's 100 fees? Bad map. Take a "
               "moment out and send it down to Tonello on the stage for a "
               "postmatch interview.")
    uncertain, why = voice_is_uncertain(context, WATCH_PARTY)
    assert uncertain, "an interview was attributed to the streamer"
    assert "broadcast takes over" in why


# ------------------------------------------- the streamer's own voice survives

KEPT = [
    pytest.param("Chat, Who's the actual favorites here? You guys watch more "
                 "Americas than me.", id="asking-chat"),
    pytest.param("I've seen two rounds today, which might be the worst two "
                 "rounds I think I've ever seen G2 play.", id="ive-seen"),
]


@pytest.mark.parametrize("quote", KEPT)
def test_the_streamer_still_gets_through_on_a_watch_party(quote):
    uncertain, _ = voice_is_uncertain(quote, WATCH_PARTY)
    assert not uncertain, "held a card that is plainly the streamer talking"


def test_an_ordinary_stream_is_not_held_for_lacking_proof():
    """The inverted burden applies ONLY to watch parties.

    On a solo stream there is one microphone, so silence about who is speaking
    is not suspicious — applying the strict rule everywhere would hold almost
    every card.
    """
    quote = "I think Neon is the most broken agent they have ever released."
    uncertain, _ = voice_is_uncertain(quote, OWN_STREAM)
    assert not uncertain


def test_the_strict_rule_needs_a_title():
    """No title must not silently mean 'watch party'."""
    quote = "I think Neon is the most broken agent they have ever released."
    assert not voice_is_uncertain(quote, "")[0]


def test_watch_party_without_matching_transcript_is_held(
        tmp_path, monkeypatch):
    batch = tmp_path / "batch.json"
    out = tmp_path / "out.json"
    card = {
        "_streamer": "sliggytv",
        "tweetDraft": "🎙️ Sliggy 🇬🇧 on Asuna's career:\n\n\"Asuna peaked again\"",
        "verbatimQuote": "Asuna peaked again",
        "leadIn": "Asuna's career",
        "vodUrl": "https://www.twitch.tv/videos/2867028916",
        "streamTitle": WATCH_PARTY,
        "startSeconds": 19340.63,
        "verify": [],
    }
    batch.write_text(json.dumps({"quotes": [card]}))
    monkeypatch.setattr(
        sys, "argv",
        ["enrich_cards.py", str(batch), "--out", str(out), "--no-images",
         "--transcripts", str(tmp_path / "missing-n-*.json")],
    )
    monkeypatch.setattr(enrich_cards, "credit_line", lambda *_args, **_kw: "")

    assert enrich_cards.main() == 0
    result = json.loads(out.read_text())["quotes"][0]

    assert result["voiceUnverified"] is True
    assert any("no matching transcript" in note for note in result["_warnings"])


def test_watch_party_with_empty_timestamp_window_is_held(
        tmp_path, monkeypatch):
    batch = tmp_path / "batch.json"
    transcript = tmp_path / "n-sliggy.json"
    out = tmp_path / "out.json"
    card = {
        "_streamer": "sliggytv",
        "tweetDraft": "🎙️ Sliggy 🇬🇧 on Asuna:\n\n\"Asuna peaked again\"",
        "verbatimQuote": "Asuna peaked again",
        "leadIn": "Asuna's career",
        "vodUrl": "https://www.twitch.tv/videos/2867028916",
        "streamTitle": WATCH_PARTY,
        "startSeconds": 19340.63,
        "verify": [],
    }
    batch.write_text(json.dumps({"quotes": [card]}))
    transcript.write_text(json.dumps({
        "vodUrl": card["vodUrl"],
        "words": [{"text": "unrelated", "start": 1.0, "end": 1.2}],
    }))
    monkeypatch.setattr(
        sys, "argv",
        ["enrich_cards.py", str(batch), "--out", str(out), "--no-images",
         "--transcripts", str(transcript)],
    )
    monkeypatch.setattr(enrich_cards, "credit_line", lambda *_args, **_kw: "")

    assert enrich_cards.main() == 0
    result = json.loads(out.read_text())["quotes"][0]
    assert result["voiceUnverified"] is True
    assert any("no transcript words near" in note
               for note in result["_warnings"])


def test_voice_hold_is_prominent_and_cannot_be_copied():
    card = {
        "_streamer": "sliggytv",
        "tweetDraft": "🎙️ Sliggy 🇬🇧 on Asuna:\n\n\"Asuna peaked again\"",
        "verbatimQuote": "Asuna peaked again",
        "vodUrl": "https://www.twitch.tv/videos/2867028916",
        "voiceUnverified": True,
        "_warnings": ["voice unverified — likely official broadcast"],
        "images": [],
    }

    html = render_deck.build([card])

    assert "VOICE HOLD" in html
    assert "UNVERIFIED SPEAKER" in html
    assert "🎙️ Sliggy 🇬🇧 on Asuna" not in html
    assert '"voiceHold": true' in html
    assert "card.voiceHold ? 'disabled'" in html


# --------------------------------------------------------------- image framing

def test_the_deck_does_not_re_crop_the_images():
    """The crop is already correct; cover would crop it a second time."""
    css = (WORKER / "render_deck.py").read_text(encoding="utf-8")
    body = css.split('"""', 2)[-1]
    code = "\n".join(l for l in body.splitlines()
                     if not l.strip().startswith(("#", "/*", "*")))
    assert ".shots img" in code
    shots_rule = code.split(".shots img", 1)[1].split("}", 1)[0]
    assert "object-fit: contain" in shots_rule, (
        "the deck re-crops images that hermes_images/crop.py already framed")
    assert "object-fit: cover" not in shots_rule


def test_the_cropper_targets_five_by_seven():
    from hermes_images.crop import TARGET_W, TARGET_H
    assert (TARGET_W, TARGET_H) == (5, 7)
