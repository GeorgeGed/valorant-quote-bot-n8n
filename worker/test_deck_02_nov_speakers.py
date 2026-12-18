"""Who the deck of 2 November said was talking.

Three cards bylined "🎙️ yayster" — a Twitch login, no flag, and a note saying
the login is not in the roster, which was true and useless. 25 cards over three
decks. The editor, 2 November: "yes yayster is yay, add the alias".

That is one of three logins the desk cannot name, and together they are the
whole of a larger number: 146 of the 727 cards in the fourteen archived decks
to 2 November carry "is not in roster.json — confirm the handle and
nationality" — thinkingmansvalo 84, timotino07 37, yayster 25 — and those 146
are exactly the cards whose byline segment carries no flag. The signal existed,
one card at a time, for eleven days, and the only thing that would have caught
it before it shipped is a test that reads the monitored roster instead of a
literal. test_every_monitored_streamer_resolves_with_a_flag does not do that
despite its name: it is a hardcoded list of nine roster SPELLINGS, which
resolve by construction, so the login-to-handle hop where all 146 live is never
exercised.

A FOURTH DEFECT WAS DIAGNOSED HERE AND WAS NOT ONE. 22 cards read
"🎙️ florescent 🇻🇳" while this repo's roster said Florescent 🇨🇦 with
flag_verified set. The byline was right: 🇻🇳 is Ava Eugene, read off vlr.gg and
written into roster_supplement.json on 29 October to override the bulk
"liquipedia Category:Canadian Players" scrape — in the tree that builds the
Cloud Run image, which this repo had diverged from. The entry is carried over
here now, and the test below pins it, because a build from this repo would have
put the scraped flag back on all 22.

The headers quoted below are the delivered strings from the saved batch.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import editorial  # noqa: E402
from card_polish import restore_speaker_flag  # noqa: E402
from collect_batches import speaker_has_no_identity  # noqa: E402
from editorial import compose_card, find_person  # noqa: E402

# The three delivered yayster headers.
YAYSTER_HEADERS = [
    "🎙️ yayster on returning to tier 1:",
    "🎙️ yayster on the suspected cheater escalating:",
    "🎙️ yayster on an unfamiliar ranked opponent:",
]

# Monitored logins the desk still cannot name, and why each is allowed to stay
# that way. The point of the list is that it is SHORT and explicit: a login
# added to production tomorrow is not on it, so the roster test below fails
# instead of shipping eleven days of flagless bylines.
AWAITING_CONFIRMATION = {
    "derrekow": (
        "setup_roster.ROSTER carries @DerrekOW and find_person('Derrek') "
        "returns a verified 🇺🇸, so this one looks as obvious as the two that "
        "were confirmed. It was put to the editor on 2 November alongside "
        "valynfps and he took valyn only. A login that merely READS like a "
        "handle is a guess, and this is the entry that records that he did "
        "not make it — do not infer it from the resemblance."),
}

# Channels that are not people. An org channel has no nationality and its cards
# should never carry a player byline, so "the desk cannot name it" is the right
# answer rather than a gap.
ORG_CHANNELS = {
    "sentinels": "an org channel, not a person — often not even VALORANT",
}


class TestALoginIsNotAPerson:
    """The johnqtcs bug, recurring for a streamer added after it was fixed."""

    def test_the_login_resolves_at_the_roster_and_not_only_at_the_alias_table(self):
        """THE fix. An alias in HANDLE_ALIASES is consulted by the three call
        sites that remember to; find_person() is consulted by everything.

        timotino07 is why the alias alone is the wrong shape: it has been in
        HANDLE_ALIASES since 26 October, and clip_channels and substance still
        call find_person() with the raw login.
        """
        person = find_person("yayster")
        assert person is not None
        assert person.handle == "Yay"
        assert person.flag_for_card() == "🇺🇸"

    @pytest.mark.parametrize("header", YAYSTER_HEADERS)
    def test_each_delivered_header_gets_the_name_and_the_flag(self, header):
        out, note = restore_speaker_flag(header, "yayster")
        assert out.startswith("🎙️ Yay 🇺🇸 on ")
        assert "yayster" not in out
        assert note

    def test_the_composer_no_longer_complains_about_the_login(self):
        card = compose_card(
            speaker="yayster",
            lead_in="returning to tier 1",
            quote="I gotta at least hit clear rank before I can even consider that.",
            speaker_confident=True,
        )
        assert card.text.startswith("🎙️ Yay 🇺🇸 on ")
        assert card.speaker == "Yay"
        assert not any("yayster" in note for note in card.verify)

    @pytest.mark.parametrize("header", YAYSTER_HEADERS)
    def test_polish_is_still_idempotent(self, header):
        once, _ = restore_speaker_flag(header, "yayster")
        twice, note = restore_speaker_flag(once, "yayster")
        assert once == twice
        assert note == ""

    def test_both_lanes_now_mean_one_person(self):
        """The clip lane already published "🎙️ Yay 🇺🇸" on 1 November while
        the same person's own stream bylined the login. One person, two
        identities, same deck."""
        assert find_person("yay").handle == find_person("yayster").handle

    def test_exactly_one_roster_entry_answers_for_him(self):
        """load_roster builds its by_handle map from the base asset BEFORE the
        supplement appends, and rebuilds `known` AFTER — so a supplement entry
        whose handle matches a player_flags row SHADOWS it rather than merging.
        Here that is harmless because both say 🇺🇸 and the supplement cites its
        reading. It is pinned so a future edit cannot quietly lose the flag."""
        answering = [
            p for p in editorial.load_roster().get("players", [])
            if {"yay", "yayster"} & (
                {(p.get("handle") or "").lower()}
                | {a.lower() for a in p.get("aliases", [])})
        ]
        assert len(answering) == 1
        assert answering[0]["flag"] == "🇺🇸"
        assert answering[0]["flag_verified"] is True
        assert "yes yayster is yay" in answering[0]["source"]

    def test_the_photo_search_can_find_him_at_all(self):
        """Not the dict literal the diff added — the merged image roster it
        feeds. "A quote from a person the image roster has never heard of
        returns no images at all", and he was not in it: 482 entries, none his.
        Region matters too, or all four Flickr accounts get searched."""
        from image_roster import load_merged

        roster, _stars = load_merged()
        entry = next(
            (p for p in roster.get("players", [])
             if (p.get("handle") or "").lower() == "yay"), None)
        assert entry is not None
        assert entry["region"] == "americas"
        assert "yayster" in [a.lower() for a in entry.get("aliases", [])]

    def test_an_unknown_login_still_buys_nothing(self):
        """The no-guessing rule is not relaxed by alias resolution."""
        assert find_person("nobodyknowsthisperson") is None
        draft = "🎙️ someone on something:"
        assert restore_speaker_flag(draft, "whoeverthatis") == (draft, "")

    def test_a_missing_speaker_does_not_raise(self):
        """enrich passes whatever the batch carried. The old code called
        speaker.lower() straight out and would raise on a null."""
        assert restore_speaker_flag("🎙️ someone on x:", None) == (
            "🎙️ someone on x:", "")


class TestASupplementEntryForSomeoneTheRosterAlreadyKnows:
    """valynfps, and why the fix that worked for yayster could not work here.

    yay is absent from the competitive roster asset, so his supplement entry
    was appended whole and the login came with it. valyn is IN that asset —
    vlr_id 3885, four transcriber manglings, team G2 — so his entry took the
    other branch, which read exactly two fields off it and dropped the rest.
    The login is the one thing a competitive roster cannot know, and it was
    the one thing being thrown away.
    """

    def test_the_login_resolves(self):
        person = find_person("valynfps")
        assert person is not None
        assert person.handle == "valyn"
        assert person.flag_for_card() == "🇺🇸"

    def test_the_card_carries_the_name_and_the_flag(self):
        card = compose_card(
            speaker="valynfps",
            lead_in="the IGL role in tier 1",
            quote="You have to be the one who is wrong out loud.",
            speaker_confident=True,
        )
        assert card.text.startswith("🎙️ valyn 🇺🇸 on ")
        assert card.speaker == "valyn"
        assert not any("valynfps" in note for note in card.verify)

    def test_the_source_assets_own_aliases_survive(self):
        """The merge ADDS. A supplement that replaced the list would cost the
        asset its four transcriber manglings, which is how "balin" and "valen"
        get recognised at all."""
        aliases = {a.lower() for a in find_person("valyn").aliases}
        assert {"balin", "ballin", "valen", "valin"} <= aliases
        assert "valynfps" in aliases

    def test_the_asset_still_owns_every_field_it_sets(self):
        """A supplement never overrides a verified source row — the entry
        restates nothing, and if it did it would still lose."""
        entry = next(p for p in editorial.load_roster()["players"]
                     if (p.get("handle") or "").lower() == "valyn")
        assert entry["handle"] == "valyn"
        # vlr.gg, 7 Dec 2026: valyn moved G2 -> FNATIC. The supplement entry
        # still says G2, so this now proves the supplement loses.
        assert entry["team"] == "FNC"
        assert entry["vlr_id"] == 3885
        assert entry["real_name"] == "Jacob Batio"

    def test_a_login_already_known_to_the_asset_is_not_duplicated(self):
        """Re-merging must not grow the list. load_roster is cached, so this
        asks the merge directly."""
        base = {"players": [{"handle": "valyn", "flag_verified": True,
                             "role": "player",
                             "aliases": ["balin", "valynfps"]}]}
        by_handle = {"valyn": base["players"][0]}
        incoming = {"handle": "valyn", "aliases": ["VALYNFPS", "valyn", "new"]}
        existing = by_handle["valyn"]
        known = {a.lower() for a in existing.get("aliases", [])}
        known.add("valyn")
        fresh = [a for a in incoming.get("aliases", []) if a.lower() not in known]
        assert fresh == ["new"]

    def test_the_merge_is_the_one_load_roster_runs(self):
        """A reimplementation above proves nothing about the real function."""
        source = Path(__file__).with_name("editorial.py").read_text()
        head = source.index("def load_roster()")
        block = source[head:head + 4000]
        assert "existing[\"aliases\"] = list(existing.get(\"aliases\", []))" in block


class TestTheFlagThatWasNotWrong:
    """florescent 🇻🇳, which this repo was about to overwrite with a scrape."""

    def test_the_researched_entry_is_in_this_repo(self):
        person = find_person("florescent")
        assert person is not None
        assert person.flag_for_card() == "🇻🇳"

    def test_the_card_composes_the_way_the_deck_published_it(self):
        card = compose_card(
            speaker="florescent",
            lead_in="shotguns before the new agent",
            quote="Shotguns are actually kind of insane right now.",
            speaker_confident=True,
        )
        assert card.text.startswith("🎙️ florescent 🇻🇳 on ")

    def test_the_entry_cites_what_it_read_and_what_it_overrides(self):
        """A flag is only as good as the reading behind it. flag_verified is
        not that reading: load_roster stamps it onto every bulk-imported row,
        so the scrape certifies itself and only a citation distinguishes
        them."""
        entry = next(
            p for p in editorial.load_roster()["players"]
            if (p.get("handle") or "").lower() == "florescent")
        assert "vlr.gg/player/17976" in entry["source"]
        assert "Category:Canadian Players" in entry["source"]

    @pytest.mark.parametrize("header", [
        "🎙️ florescent 🇻🇳 on shotguns before the new agent:",
        "🎙️ florescent 🇻🇳 on moving to Texas for open qualifiers:",
        "🎙️ florescent 🇻🇳 on Hush being the most fun agent:",
    ])
    def test_polish_leaves_a_correct_byline_completely_alone(self, header):
        assert restore_speaker_flag(header, "florescent") == (header, "")

    def test_a_missing_flag_is_still_restored(self):
        """The function's original job, unchanged by any of this."""
        out, note = restore_speaker_flag(
            "🎙️ johnqtcs on Neon being overpowered:", "johnqtcs")
        assert out.startswith("🎙️ JohnQT 🇲🇦 on ")
        assert note

    def test_an_unverified_nationality_is_still_never_published(self):
        import editorial as ed

        unverified = next(
            (p for p in ed.load_roster().get("players", [])
             if p.get("flag") and not p.get("flag_verified")), None)
        if unverified is None:
            pytest.skip("no unverified-flag player in the roster to test with")
        draft = f"🎙️ {unverified['handle']} on something:"
        assert restore_speaker_flag(draft, unverified["handle"]) == (draft, "")


class TestTheNoteIsAppendedOnce:
    """Re-running enrichment over its own output is the documented workflow,
    and the append that carries this note was not guarded. Cards 5 and 45 of
    the 2 November deck each shipped the same VERIFY line twice."""

    def test_three_enrich_passes_leave_one_copy(self):
        card = {"tweetDraft": "🎙️ yayster on returning to tier 1:\n\n\"Sure.\"",
                "_warnings": []}
        for _ in range(3):
            polished, note = restore_speaker_flag(
                card.get("tweetDraft") or "", "yayster")
            if note:
                card["tweetDraft"] = polished
                warnings = card.setdefault("_warnings", [])
                if note not in warnings:
                    warnings.append(note)
        assert card["_warnings"] == ["speaker flag restored: Yay 🇺🇸"]

    def test_the_guard_is_the_one_enrich_actually_runs(self):
        """A test that reimplements the call site proves nothing about it."""
        source = Path(__file__).with_name("enrich_cards.py").read_text()
        head = source.index("polished, flag_note = restore_speaker_flag(")
        block = source[head:head + 900]
        assert "if flag_note not in warnings:" in block


class TestOneLineAboutTheRunNotOneNotePerCard:
    """A monitored channel with no identity at all is a run-level fact.

    The per-card note fired 146 times across fourteen decks and never got
    acted on, because read one card at a time it looks like a quibble about
    one quote. This line reaches the job log, not the deck — the roster test
    below is the half that fails before a deck is built.
    """

    def test_a_login_the_desk_cannot_name_is_reported(self):
        assert speaker_has_no_identity("thinkingmansvalo")

    @pytest.mark.parametrize("login", [
        "yayster",      # fixed by this commit
        "valynfps",     # fixed by this commit, through the merge
        "timotino07",   # fixed 26 October, never deployed
        "johnqtcs",     # the original
        "sliggytv", "gofns", "florescent", "tarik", "subroza", "sideshow",
    ])
    def test_a_login_that_resolves_is_not_reported(self, login):
        assert not speaker_has_no_identity(login)

    @pytest.mark.parametrize("value", ["?", "", None, 123, 1.5, True, b"yay"])
    def test_nothing_that_is_not_a_login_is_called_nameless(self, value):
        """main() reads these keys out of another process's JSON, and it runs
        AFTER the deck has been written — a crash here loses nothing but tells
        the job it failed. The per-streamer tally above it already tolerated a
        number."""
        assert not speaker_has_no_identity(value)

    def test_an_x_handle_is_not_an_unnamed_login(self):
        """audit.expected_byline lstrips "@" before resolving, so those cards
        byline correctly. Calling them nameless would be a false accusation."""
        assert not speaker_has_no_identity("@yay")
        assert not speaker_has_no_identity("@Sliggy")

    def test_a_resolving_person_without_a_verified_flag_is_not_reported(self):
        """Flagless on purpose is not nameless. "No flag beats a guessed one"
        is a rule, not a defect — inspire is the live case."""
        import editorial as ed

        unverified = next(
            (p for p in ed.load_roster().get("players", [])
             if p.get("flag") and not p.get("flag_verified")), None)
        if unverified is None:
            pytest.skip("no unverified-flag player in the roster to test with")
        assert not speaker_has_no_identity(unverified["handle"])


def monitored_logins() -> list[str]:
    """Every login setup_roster.py would put under monitoring.

    Read by AST because the module cannot be imported — it raises on a missing
    DASHBOARD_PASSWORD at line 13 and POSTs a login at line 75. This is the
    same parser test_roster_focus.py uses for the same reason.
    """
    source = Path(__file__).with_name("setup_roster.py").read_text()
    tree = ast.parse(source)
    roster = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "ROSTER"
                for t in node.targets))
    return [row[0] for row in roster]


class TestEveryMonitoredLoginCanBeNamed:
    """The test the suite did not have, and the only one here that would have
    caught this before a card shipped.

    It reads the monitored roster rather than a list of logins that have
    already shipped, so a channel added tomorrow fails the suite instead of
    bylining its raw login for eleven days.
    """

    def test_the_roster_is_actually_being_read(self):
        logins = monitored_logins()
        assert len(logins) >= 20
        assert "gofns" in logins and "sliggytv" in logins

    @pytest.mark.parametrize("login", monitored_logins())
    def test_each_monitored_login_resolves_or_is_accounted_for(self, login):
        if login in AWAITING_CONFIRMATION or login in ORG_CHANNELS:
            pytest.skip(
                (AWAITING_CONFIRMATION | ORG_CHANNELS)[login])
        assert not speaker_has_no_identity(login), (
            f"{login} would byline its raw Twitch login with no flag on every "
            f"card. Either add the login to that person's aliases in "
            f"roster_supplement.json, or put it in AWAITING_CONFIRMATION with "
            f"the reason.")

    @pytest.mark.parametrize(
        "login", sorted(AWAITING_CONFIRMATION) + sorted(ORG_CHANNELS))
    def test_the_exception_list_does_not_outlive_its_reason(self, login):
        """An exception that has quietly started resolving is a line nobody
        will delete. This is what makes the list stay short."""
        assert speaker_has_no_identity(login), (
            f"{login} resolves now — delete it from the exception list")

    def test_the_pending_login_is_one_confirmed_line_away(self):
        """The ask is concrete and the answer is still outstanding: Derrek is
        on the roster with a verified flag, and derrekow is almost certainly
        his channel. Almost certainly is not the standard."""
        assert find_person("Derrek").flag_for_card() == "🇺🇸"
        assert speaker_has_no_identity("derrekow")
