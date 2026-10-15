"""Cross-streamer duplicate detection.

Co-streamers watch the same match and reach the same conclusion minutes apart.
The corpus shipped johnqt and Zellsis both saying a player who has been
negative for twenty games goes plus twenty against them — different words, same
card. Exact-match dedup never caught it, so both would have been posted.

The risk in the other direction is worse: two genuinely different takes about
the same team share a lot of vocabulary, and merging them silently loses a card.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect_batches  # noqa: E402
from collect_batches import (  # noqa: E402
    duplicate_owner,
    fingerprint,
    shared_phrase_owner,
)

THRESHOLD = 0.5


def _is_dup(a: str, b: str) -> bool:
    by_words = duplicate_owner(
        fingerprint(b), [(fingerprint(a), "other")], THRESHOLD
    )
    by_phrase = shared_phrase_owner(b, [(a, "other")])
    return by_words is not None or by_phrase is not None


SAME_TAKE = [
    pytest.param(
        "I swear every time it's like a player that hasn't been positive for "
        "the best 20 games goes plus 20 against me",
        "I swear every time, it's like a player that hasn't been for the past "
        "20 games goes plus 20 against me",
        id="zellsis-and-johnqt-same-observation",
    ),
    pytest.param(
        "The way I got flamed this year for my team's mistakes",
        "The way I got flame this year for my team's mistakes, it's your fault",
        id="same-line-heard-twice",
    ),
    pytest.param(
        "I think Phoenix is the most fun agent to play. You need to play this every game.",
        "I think Phoenix is the most fun agent to play. I think I'm gonna dog again.",
        id="shanks-and-s0m-same-phoenix-take",
    ),
]

DIFFERENT_TAKES = [
    pytest.param(
        "Too many mistakes that they're making individually, which is overheating",
        "They're playing better for 70 percent of the round and the other 30 "
        "percent is abysmal",
        id="two-different-prx-criticisms",
    ),
    pytest.param(
        "I still think LEV is the best team in the world",
        "I think 100T is unbelievable, by far one of the best teams in the world",
        id="best-team-but-different-teams",
    ),
    pytest.param(
        "PRX and G2 are trying to get knocked out as soon as possible",
        "When it gets to this critical moment in Americas playoffs it is always "
        "G2 that step up",
        id="two-different-g2-takes",
    ),
    pytest.param(
        "Phoenix flash is extremely strong on Bind",
        "Phoenix flash is weak but his wall and ultimate need buffs on Bind",
        id="different-agent-balance-claims",
    ),
    pytest.param(
        "I think this is one of the best teams in the world",
        "I think this is one of the worst maps in the pool",
        id="generic-six-word-opening",
    ),
    pytest.param(
        "To be honest I think that the new roster can win Champions",
        "To be honest I think that the ranked system needs a rework",
        id="generic-seven-word-opening",
    ),
]


@pytest.mark.parametrize("first,second", SAME_TAKE)
def test_the_same_take_is_dropped_once(first, second):
    """Posting one take twice from two co-streamers reads as a bot."""
    assert _is_dup(first, second)


@pytest.mark.parametrize("first,second", DIFFERENT_TAKES)
def test_different_takes_about_the_same_team_survive(first, second):
    """Shared vocabulary is not a shared point."""
    assert not _is_dup(first, second)


def test_short_quotes_are_never_merged():
    """With four meaningful words, high overlap is coincidence."""
    assert not _is_dup("If we're going to lose, fast", "We're going to lose")


def test_the_strongest_version_survives():
    """Dedup runs in score order, so the better card is the one kept.

    Both streamers said it; the card that ranked higher is the one that should
    reach review, not whichever file was read first.
    """
    import collect_batches

    pool = [
        {"verbatimQuote": "a player that hasn't been positive for 20 games goes "
                          "plus 20 against me every single time",
         "_streamer": "zellsis", "_score": 1.9},
        {"verbatimQuote": "a player that hasn't been positive for 20 games goes "
                          "plus 20 against me every time",
         "_streamer": "johnqt", "_score": 1.1},
    ]
    pool.sort(key=lambda q: -q["_score"])
    prints: list[tuple[frozenset[str], str]] = []
    kept = []
    for quote in pool:
        fp = collect_batches.fingerprint(quote["verbatimQuote"])
        if collect_batches.duplicate_owner(fp, prints, THRESHOLD):
            continue
        prints.append((fp, quote["_streamer"]))
        kept.append(quote["_streamer"])

    assert kept == ["zellsis"], "the higher-scoring card must be the survivor"


def test_collection_score_preserves_zero_and_does_not_reweight_pipeline_rank():
    score = getattr(collect_batches, "collection_score", None)
    assert score is not None, "production needs one explicit collection-score contract"

    assert score({"_rank": 0.0, "shelfLife": "evergreen"}, 1.0) == 0.0
    assert score({"_rank": 2.0, "shelfLife": "evergreen"}, 1.0) == 2.0
    assert score({"_rank": 2.0, "shelfLife": "hours"}, 1.12) == 2.24
    assert score({"_rank": None, "shelfLife": "evergreen"}, 1.0) == 0.0
    assert score({"_rank": "nan", "shelfLife": "evergreen"}, 1.0) == 0.0
    # Legacy/manual batches without pipeline rank still receive shelf ordering.
    assert score({"shelfLife": "evergreen"}, 1.0) == 1.4


def test_voice_hold_requires_cross_stream_verbatim_overlap():
    retained = [{
        "_streamer": "shanks_ttv",
        "verbatimQuote": "I think Phoenix is the most fun agent to play every game",
    }]
    mark = collect_batches.mark_cross_stream_shared_audio

    assert not mark(
        retained, "shanks_ttv", "shanks_ttv",
        "I think Phoenix is the most fun agent to play every game",
    )
    assert not mark(
        retained, "shanks_ttv", "s0mcs",
        "Phoenix is strong because his flashes create space on every map",
    )
    assert "voiceUnverified" not in retained[0]
    assert mark(
        retained, "shanks_ttv", "s0mcs",
        "I think Phoenix is the most fun agent to play every game",
    )
    assert retained[0]["voiceUnverified"] is True


# ---------------------------------------------------------------------------
# 15 October 2026. Six of twelve cards were two complaints: johnqt called the
# new agent bad four times and Subroza said his ranked lobbies were unwinnable
# twice. Every quote below is the verbatim text from that night's batches,
# gs://polymarketval-quote-state/work/c-{subroza-2900689388,
# johnqtcs-2900291990,zellsis-2901016504}.json.

JOHNQT_AGENT_USELESS = (
    "This agent is so shit. What does my agent even do? My abilities are so bad."
)
JOHNQT_AGENT_UTILITY = (
    "Honestly playing this Agent when I don't even want to play the game is "
    "like questionable Like He nades Why would I buy any of his utility Why "
    "should I even do it"
)
JOHNQT_AGENT_SHIPPED = (
    "Oh my god bro These guys belong to the fucking Taliban I swear Who "
    "actually made this Agent The worst part they actually were testing it "
    "for months They were like yeah shape this shit This is good I'm "
    "surprised they Haven't buffed him at all"
)
JOHNQT_AGENT_ANGRY = (
    "This Agent is so Like actually It makes me so angry This Agent actually "
    "makes me so angry It's so bad"
)
JOHNQT_ECO = (
    "I just can't Like this is why I hate playing Ecos Cause it's like Like "
    "next time every time I play Ecos I'm gonna just go and fight and just "
    "play like a moron"
)
SUBROZA_RANKED_HARDEST = (
    "I genuinely think I have the hardest Valorant games of all time Like no "
    "joke I have the hardest Valorant games I play this game on legendary "
    "mode every day"
)
SUBROZA_RANKED_RADIANT = (
    "Every game Every game is gonna be something Every game is gonna be "
    "something It's a NoCom DC Quintree Thunderpik Just pick your poison "
    "brother Why are you guys getting excited It's even possible for me to "
    "get Radiant this stream"
)
SUBROZA_RANKED_BORING = (
    "Those games Lucas make me want to like rip my head open Like I'm not "
    "even joking Those like Op Simulator walk around games like holy fuck I "
    "genuinely like want to go on my phone and watch Reels Like it's so boring"
)
SUBROZA_ANTICHEAT = (
    "They're not doing shit dude, every fucking game is shit Alright guys get "
    "up Get the AWP man, get the AWP I fucking hate that shit, it's so "
    "annoying, it's so annoying to open twitter and then I see them brag "
    "about how like, some shit they did And they're fucking useless, holy "
    "shit bro, no hate"
)
ZELLSIS_SKYE = (
    "Sky is just the most broken, broken agent in the game, possibly. "
    "Droning, droning, not breaking. It's on me, it's on me."
)


def _repeats(first: str, second: str, streamer: str = "johnqtcs") -> bool:
    """Would the second card lose its slot to the first, by the same speaker?"""
    seen = [(collect_batches.take_key(first), streamer)]
    owner = collect_batches.repeat_take_owner(
        collect_batches.take_key(second), streamer, seen)
    return owner is not None


SAME_SUBJECT_SAME_VERDICT = [
    pytest.param(JOHNQT_AGENT_USELESS, JOHNQT_AGENT_UTILITY,
                 id="agent-useless-and-not-worth-buying-utility-for"),
    pytest.param(JOHNQT_AGENT_USELESS, JOHNQT_AGENT_SHIPPED,
                 id="agent-useless-and-riot-shipped-it-bad"),
    pytest.param(JOHNQT_AGENT_USELESS, JOHNQT_AGENT_ANGRY,
                 id="agent-useless-and-agent-makes-him-angry"),
    pytest.param(SUBROZA_RANKED_HARDEST, SUBROZA_RANKED_RADIANT,
                 id="hardest-games-of-all-time-and-radiant-impossible"),
]


@pytest.mark.parametrize("keeper,repeat", SAME_SUBJECT_SAME_VERDICT)
def test_one_speaker_saying_it_twice_is_one_card(keeper, repeat):
    """Four cards of johnqt on the new agent read as a bot, not a desk."""
    assert _repeats(keeper, repeat)


def test_the_word_overlap_gate_could_never_have_caught_these():
    """Why a new gate rather than a lower --dup-threshold.

    Measured on the three real batches: the strongest same-speaker overlap in
    the agent cluster is 0.200 and the Subroza pair is 0.061, both far under
    the 0.5 threshold. Coming down to 0.12 to reach them would first merge
    Subroza's anti-cheat card with his Radiant card, which are two takes.
    """
    for keeper, repeat in [
        (JOHNQT_AGENT_USELESS, JOHNQT_AGENT_UTILITY),
        (JOHNQT_AGENT_USELESS, JOHNQT_AGENT_SHIPPED),
        (JOHNQT_AGENT_USELESS, JOHNQT_AGENT_ANGRY),
        (SUBROZA_RANKED_HARDEST, SUBROZA_RANKED_RADIANT),
    ]:
        assert not _is_dup(keeper, repeat)

    first = fingerprint(SUBROZA_ANTICHEAT)
    second = fingerprint(SUBROZA_RANKED_RADIANT)
    overlap = len(first & second) / len(first | second)
    assert 0.11 < overlap < 0.13, (
        "the anti-cheat/Radiant pair is the floor a threshold cannot go under"
    )


def test_the_same_subject_with_a_different_verdict_is_a_different_card():
    """The reason subject alone cannot be the gate.

    "ranked is so boring, I want to go watch Reels" and "ranked is the hardest
    it has ever been" are both Subroza on ranked, and they are two cards. A
    subject-only version of this gate cut this pair too: on the 15 October
    deck it was 3 right and 2 wrong.
    """
    assert not _repeats(SUBROZA_RANKED_BORING, SUBROZA_RANKED_HARDEST, "subroza")
    assert not _repeats(SUBROZA_RANKED_HARDEST, SUBROZA_RANKED_BORING, "subroza")


def test_a_different_subject_is_a_different_card():
    """johnqt's eco-round card is not his agent card, and both are his."""
    assert not _repeats(JOHNQT_AGENT_USELESS, JOHNQT_ECO)
    assert not _repeats(SUBROZA_RANKED_HARDEST, SUBROZA_ANTICHEAT, "subroza")


def test_two_streamers_with_the_same_complaint_both_survive():
    """One streamer saying it four times is one card. Two streamers is a story.

    Zellsis calling Skye broken and johnqt calling his agent bad must not
    cross, and neither must the same sentence from two mouths.
    """
    seen = [(collect_batches.take_key(JOHNQT_AGENT_USELESS), "johnqtcs")]
    assert collect_batches.repeat_take_owner(
        collect_batches.take_key(JOHNQT_AGENT_ANGRY), "zellsis", seen) is None
    assert collect_batches.repeat_take_owner(
        collect_batches.take_key(ZELLSIS_SKYE), "zellsis", seen) is None


def test_a_named_agent_is_not_the_generic_agent_subject():
    """"Skye is the most broken agent" is about Skye, not about agents."""
    assert collect_batches.take_subject(ZELLSIS_SKYE) == "agent:skye"
    assert collect_batches.take_subject(JOHNQT_AGENT_USELESS) == "agent"
    assert not _repeats(ZELLSIS_SKYE, JOHNQT_AGENT_ANGRY, "zellsis")


def test_havent_is_not_the_map_haven():
    """The first run read "I'm surprised they Haven't buffed him" as Haven.

    A card that resolved to a map could never collide with the agent cards it
    belongs with, so the whole cluster escaped the gate.
    """
    assert collect_batches.take_subject(JOHNQT_AGENT_SHIPPED) == "agent"


def test_ambient_profanity_is_not_a_verdict():
    """Subroza's anti-cheat card says "that shit" twice and means nothing by it.

    Bare "shit" counts only in predicate position, where it is the thing being
    said about the subject: "this agent is so shit" does, "some shit they did"
    does not.
    """
    assert "bad" in collect_batches.stated_verdicts("This agent is so shit")
    assert "bad" not in collect_batches.stated_verdicts(
        "I see them brag about some shit they did")


def test_a_denied_verdict_is_not_that_verdict():
    """sliggytv defending T1 was merged with a card about an open group draw.

    "I don't think their map pool's that bad" is a defence of the map pool.
    Before the denial rule the sweep counted it as a map-pool complaint.
    """
    defence = ("I don't think their map pool's that bad Maybe it's not the "
               "best actually No their map pool's got pretty good man")
    group_draw = ("Everyone should have been super happy to be in that group. "
                  "Everyone had like a pretty bad map pull. It was an open group.")
    assert collect_batches.stated_verdicts(defence) == frozenset()
    assert not _repeats(group_draw, defence, "sliggytv")


def test_a_verdict_on_himself_is_not_a_verdict_on_the_subject():
    """ardiis saying "I think I'm bad to my viewers" is not "ranked is bad".

    It was merged with his separate card about ranked paranoia over high pings
    until the first-person rule went in.
    """
    looks_like_plat = (
        "If you didn't know my rank if you didn't know I was a 1v3 Copenhagen "
        "winner you would say this is like plat elo chat This actually looks "
        "like I think I'm bad to my viewers bro They're watching a top 50 "
        "Radiant game I think any of your viewers could do better")
    ping_paranoia = (
        "That's how bad ranked is going to look to my head bro, what? Like "
        "you start seeing these high pings and you start thinking who is he "
        "really?")
    assert collect_batches.stated_verdicts(looks_like_plat) == frozenset()
    assert not _repeats(looks_like_plat, ping_paranoia, "ardiis")


def test_a_card_that_names_a_real_team_is_exempt():
    """Two criticisms of the same team are two cards, and always have been.

    curry's "NRG are unbelievably good on this map" and his "the veto here is
    just terrible" both resolved to map:lotus and were merged in the first
    sweep. They are a performance read and a veto read.
    """
    performance = ("They're just unbelievably bad on this map NRG are "
                   "unbelievably good on this map That's why it looks like this")
    veto = ("The veto here is just terrible Like there's no reason to let "
            "Lotus and NRG load this into their best map")
    assert collect_batches.take_key(performance) == ("", frozenset())
    assert not _repeats(performance, veto, "curry")


@pytest.mark.parametrize("first,second", DIFFERENT_TAKES)
def test_the_existing_different_takes_survive_the_take_gate(first, second):
    """The word-overlap gate's own fixtures, now read by one speaker.

    These are the pairs the desk has already decided are two cards. A subject
    gate that cut any of them would be undoing a settled decision.
    """
    assert not _repeats(first, second, "fns")
    assert not _repeats(second, first, "fns")


def test_a_subject_with_no_verdict_is_never_dropped():
    """No verdict means no evidence that the two cards say the same thing."""
    assert collect_batches.stated_verdicts(
        "Neon might be the most picked agent outside of Omen") == frozenset()
    assert not _repeats(
        "Neon has the highest pick rate across a lot of maps",
        "I think Neon might be the most picked outside of Omen", "tenz")


def test_the_strongest_version_of_a_repeated_take_survives():
    """Score order, same as the word-overlap gate: strongest keeps the slot.

    Real scores from the 15 October batch. johnqt's four agent cards ranked
    1.0101, 1.0097, 0.9580 and 0.8772; the one that reaches the deck is the
    1.0101.
    """
    pool = [
        {"verbatimQuote": JOHNQT_AGENT_ANGRY, "_streamer": "johnqtcs",
         "_score": 0.8772},
        {"verbatimQuote": JOHNQT_AGENT_USELESS, "_streamer": "johnqtcs",
         "_score": 1.0101},
        {"verbatimQuote": JOHNQT_AGENT_SHIPPED, "_streamer": "johnqtcs",
         "_score": 0.9580},
    ]
    pool.sort(key=lambda q: -q["_score"])
    takes: list[tuple[tuple[str, frozenset[str]], str]] = []
    kept = []
    for quote in pool:
        take = collect_batches.take_key(quote["verbatimQuote"])
        if collect_batches.repeat_take_owner(take, quote["_streamer"], takes):
            continue
        takes.append((take, quote["_streamer"]))
        kept.append(quote["_score"])

    assert kept == [1.0101], "the strongest agent card is the only survivor"


def test_the_deck_reports_every_take_it_dropped(tmp_path, monkeypatch, capsys):
    """A silent drop is how good cards disappear and nobody finds out."""
    import json

    batch = tmp_path / "johnqtcs.json"
    out = tmp_path / "deck.json"
    batch.write_text(json.dumps({
        "streamer": "johnqtcs",
        "quotes": [
            {"verbatimQuote": JOHNQT_AGENT_USELESS,
             "leadIn": "his agent feeling useless",
             "shelfLife": "evergreen", "_rank": 1.0101},
            {"verbatimQuote": JOHNQT_AGENT_ANGRY,
             "leadIn": "the new agent being awful",
             "shelfLife": "evergreen", "_rank": 0.8772},
        ],
    }))
    monkeypatch.setattr(
        collect_batches, "_audited_batch",
        lambda path: (json.loads(path.read_text()), set()))
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch), "--out", str(out)])

    assert collect_batches.main() == 0
    printed = capsys.readouterr().out
    assert "REPEATED TAKE" in printed
    assert "johnqtcs already has this take (agent: bad)" in printed
    assert "This Agent is so Like actually" in printed

    kept = json.loads(out.read_text())["quotes"]
    assert [q["leadIn"] for q in kept] == ["his agent feeling useless"]
