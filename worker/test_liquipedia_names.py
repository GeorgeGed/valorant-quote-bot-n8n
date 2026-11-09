from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import editorial
import enrich_cards
import liquipedia_names
import render_deck
from enrich_cards import verify_card_player_names
from liquipedia_names import (
    API_URL,
    LiquipediaNameVerifier,
    PORTAL_URL,
    RequestPacer,
    build_portal_index,
    load_or_refresh,
    parse_portal_names,
    refresh_portal_index,
    reserve_parse_start,
)


def test_portal_index_uses_unique_casing_and_refuses_conflicts():
    html = """
    <span class="name"><a href="/valorant/TenZ" title="TenZ">TenZ</a></span>
    <span class="name"><a href="/valorant/f0rsakeN" title="F0rsaken">f0rsakeN</a></span>
    <span class="name"><a href="/valorant/Leaf" title="Leaf">Leaf</a></span>
    <span class="name"><a href="/valorant/leaf" title="Leaf (Finnish player)">leaf</a></span>
    """

    names = parse_portal_names(html)
    index = build_portal_index(names)

    assert index["canonical"]["tenz"] == "TenZ"
    assert index["canonical"]["f0rsaken"] == "f0rsakeN"
    assert "leaf" not in index["canonical"]
    assert index["conflicts"]["leaf"] == ["Leaf", "leaf"]


def test_refresh_spaces_region_parse_requests_at_30_second_limit(tmp_path):
    now = [100.0]
    sleeps = []
    calls = []

    class Response:
        def __init__(self, region):
            self.region = region

        def raise_for_status(self):
            pass

        def json(self):
            region = self.region.replace(" & Middle East", "")
            return {
                "parse": {
                    "text": (
                        '<span class="name"><a href="/valorant/'
                        f'{region}" title="{region}">{region}</a></span>'
                    )
                }
            }

    class Session:
        def get(self, url, *, params, headers, timeout):
            calls.append((now[0], url, params, headers, timeout))
            return Response(params["page"].rsplit("/", 1)[-1])

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    pacer = RequestPacer(
        interval_seconds=30.0,
        clock=lambda: now[0],
        sleep=sleep,
    )
    cache = tmp_path / "names.json"
    payload = refresh_portal_index(
        cache,
        session=Session(),
        pacer=pacer,
        wall_clock=lambda: now[0],
        minimum_names=6,
    )

    assert payload["playerCount"] == 6
    assert [call[0] for call in calls] == [100.0, 130.0, 160.0, 190.0, 220.0, 250.0]
    assert all(call[2]["action"] == "parse" for call in calls)
    assert [call[2]["page"] for call in calls] == [
        "Portal:Players/Europe",
        "Portal:Players/CIS",
        "Portal:Players/Americas",
        "Portal:Players/Oceania",
        "Portal:Players/Asia",
        "Portal:Players/Africa & Middle East",
    ]
    assert sleeps == [30.0] * 5
    marker = cache.with_name(f".{cache.name}.parse-attempt")
    assert float(marker.read_text(encoding="utf-8")) == 250.0


def test_concurrent_parse_reservations_are_serialized(tmp_path):
    cache = tmp_path / "names.json"
    starts = []
    gate = threading.Barrier(2)

    def reserve():
        gate.wait(timeout=2)
        starts.append(
            reserve_parse_start(
                cache,
                interval_seconds=0.05,
            )
        )

    threads = [threading.Thread(target=reserve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)

    starts.sort()
    assert len(starts) == 2
    assert starts[1] - starts[0] >= 0.045


def test_refresh_persists_source_and_region_metadata(tmp_path):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            html = "".join(
                '<span class="name"><a href="/valorant/'
                f'{region}" title="{region}">{region}</a></span>'
                for region in ("Europe", "CIS", "Americas", "Oceania", "Asia", "Africa")
            )
            return {"parse": {"text": html}}

    class Session:
        def get(self, *_args, **_kwargs):
            return Response()

    cache = tmp_path / "liquipedia-player-names.json"
    payload = refresh_portal_index(
        cache,
        session=Session(),
        parse_interval_seconds=0,
        now=1_700_000_000,
        minimum_names=6,
    )

    assert payload["source"] == PORTAL_URL
    assert payload["playerCount"] == 6
    assert payload["canonical"]["americas"] == "Americas"
    assert payload["regions"] == [
        "Europe", "CIS", "Americas", "Oceania", "Asia", "Africa & Middle East"
    ]
    assert cache.exists()


def test_recent_failed_parse_attempt_defers_a_repeat(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    calls = []

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            calls.append("called")
            raise TimeoutError("source timed out")

    first = load_or_refresh(
        cache,
        session=BrokenSession(),
        wall_clock=lambda: 100.0,
        now=100.0,
    )
    second = load_or_refresh(
        cache,
        session=BrokenSession(),
        wall_clock=lambda: 110.0,
        now=110.0,
    )

    assert first["unavailable"] is True
    assert second["unavailable"] is True
    assert "deferred" in second["refreshError"]
    assert calls == ["called"]


def test_stale_valid_cache_survives_a_failed_refresh(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    cached = {
        "source": PORTAL_URL,
        "fetchedAtEpoch": 100.0,
        "playerCount": 1_201,
        "canonical": {
            "tenz": "TenZ",
            **{f"player{i}": f"Player{i}" for i in range(1_200)},
        },
        "conflicts": {},
        "profiles": {},
    }
    cache.write_text(json.dumps(cached), encoding="utf-8")

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("source timed out")

    payload = load_or_refresh(
        cache,
        session=BrokenSession(),
        now=100_000.0,
        max_age_seconds=60,
        minimum_names=1_000,
    )

    assert payload["canonical"]["tenz"] == "TenZ"
    assert payload["stale"] is True
    assert "timed out" in payload["refreshError"]
    assert json.loads(cache.read_text(encoding="utf-8")) == cached


def test_stale_refresh_failure_does_not_fan_out_profile_requests(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    canonical = {f"player{i}": f"Player{i}" for i in range(1_200)}
    cache.write_text(json.dumps({
        "source": PORTAL_URL,
        "fetchedAtEpoch": 100.0,
        "playerCount": len(canonical),
        "canonical": canonical,
        "conflicts": {},
        "profiles": {},
    }))

    class BrokenRefresh:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("portal timed out")

    index = load_or_refresh(
        cache,
        session=BrokenRefresh(),
        now=100_000.0,
        max_age_seconds=60,
        minimum_names=1_000,
    )
    profile_calls = []

    class ProfileSession:
        def get(self, *_args, **_kwargs):
            profile_calls.append("called")
            raise AssertionError("profile API must not run after refresh failure")

    result = LiquipediaNameVerifier(index, session=ProfileSession()).resolve("aspas")

    assert result["verified"] is False
    assert "stale" in result["reason"].lower()
    assert profile_calls == []


def test_declared_count_cannot_mask_a_truncated_cache(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    cache.write_text(
        json.dumps(
            {
                "source": PORTAL_URL,
                "fetchedAtEpoch": 100.0,
                "playerCount": 5_000,
                "canonical": {"tenz": "TenZ"},
                "conflicts": {},
                "profiles": {},
            }
        ),
        encoding="utf-8",
    )

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("source timed out")

    payload = load_or_refresh(cache, session=BrokenSession(), now=100_000.0)

    assert payload["unavailable"] is True
    assert payload["playerCount"] == 0


def test_declared_count_must_equal_the_actual_index_size(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    canonical = {f"player{i}": f"Player{i}" for i in range(1_200)}
    cache.write_text(
        json.dumps(
            {
                "source": PORTAL_URL,
                "fetchedAtEpoch": 100.0,
                "playerCount": 1_201,
                "canonical": canonical,
                "conflicts": {},
                "profiles": {},
            }
        ),
        encoding="utf-8",
    )

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("source timed out")

    payload = load_or_refresh(cache, session=BrokenSession(), now=100_000.0)

    assert payload["unavailable"] is True
    assert payload["playerCount"] == 0


def test_malformed_cache_timestamp_is_ignored_instead_of_crashing(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    cache.write_text(
        json.dumps(
            {
                "source": PORTAL_URL,
                "fetchedAtEpoch": "not-a-timestamp",
                "playerCount": 1_200,
                "canonical": {
                    f"player{i}": f"Player{i}" for i in range(1_200)
                },
                "conflicts": {},
                "profiles": {},
            }
        ),
        encoding="utf-8",
    )

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("source timed out")

    payload = load_or_refresh(cache, session=BrokenSession(), now=100_000.0)

    assert payload["unavailable"] is True
    assert payload["playerCount"] == 0


def test_malformed_canonical_values_invalidate_the_cache(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    canonical: dict[str, object] = {
        f"player{i}": f"Player{i}" for i in range(1_200)
    }
    canonical["tenz"] = ["TenZ"]
    cache.write_text(
        json.dumps(
            {
                "source": PORTAL_URL,
                "fetchedAtEpoch": 100.0,
                "playerCount": len(canonical),
                "canonical": canonical,
                "conflicts": {},
                "profiles": {},
            }
        ),
        encoding="utf-8",
    )

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("source timed out")

    payload = load_or_refresh(cache, session=BrokenSession(), now=100_000.0)

    assert payload["unavailable"] is True
    assert payload["playerCount"] == 0


def test_malformed_cached_profile_invalidates_the_cache(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    canonical = {f"player{i}": f"Player{i}" for i in range(1_200)}
    cache.write_text(
        json.dumps(
            {
                "source": PORTAL_URL,
                "fetchedAtEpoch": 100.0,
                "playerCount": len(canonical),
                "canonical": canonical,
                "conflicts": {},
                "profiles": {
                    "aspas": {
                        "verified": True,
                        "canonical": 123,
                        "basis": "profile",
                        "url": "https://liquipedia.net/valorant/Aspas",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("source timed out")

    payload = load_or_refresh(cache, session=BrokenSession(), now=100_000.0)

    assert payload["unavailable"] is True
    assert payload["playerCount"] == 0


def test_null_profiles_invalidates_the_cache_before_verifier_use(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    canonical = {f"player{i}": f"Player{i}" for i in range(1_200)}
    cache.write_text(json.dumps({
        "source": PORTAL_URL,
        "fetchedAtEpoch": 100.0,
        "playerCount": len(canonical),
        "canonical": canonical,
        "conflicts": {},
        "profiles": None,
    }))

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("source timed out")

    index = load_or_refresh(
        cache,
        session=BrokenSession(),
        now=100.0,
        minimum_names=1_000,
    )

    assert index["unavailable"] is True
    result = LiquipediaNameVerifier(index).resolve("aspas")
    assert result["verified"] is False
    assert "unavailable" in result["reason"]


def test_malformed_cache_is_ignored_instead_of_crashing(tmp_path):
    cache = tmp_path / "liquipedia-player-names.json"
    cache.write_text(
        json.dumps({"playerCount": "not-a-number", "canonical": {}}),
        encoding="utf-8",
    )

    class BrokenSession:
        def get(self, *_args, **_kwargs):
            raise TimeoutError("source timed out")

    payload = load_or_refresh(cache, session=BrokenSession(), now=100_000.0)

    assert payload["unavailable"] is True
    assert payload["playerCount"] == 0


def test_unavailable_portal_does_not_fan_out_profile_requests():
    class Session:
        def get(self, *_args, **_kwargs):
            raise AssertionError("profile API must not run without a valid portal index")

    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 0,
            "canonical": {},
            "conflicts": {},
            "profiles": {},
            "unavailable": True,
            "refreshError": "portal timed out",
        },
        session=Session(),
    )

    result = verifier.resolve("Aspas")

    assert result["verified"] is False
    assert "portal unavailable" in result["reason"]
    assert verifier.profile_requests == 0


def test_profile_fallback_uses_mediawiki_revisions_api():
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "query": {
                    "pages": [
                        {
                            "title": "Aspas",
                            "revisions": [
                                {
                                    "slots": {
                                        "main": {
                                            "content": "{{Infobox player\n|id=aspas\n}}"
                                        }
                                    }
                                }
                            ],
                        }
                    ]
                }
            }

    class Session:
        def get(self, url, *, params, headers, timeout):
            calls.append((url, params, headers, timeout))
            return Response()

    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 5_000,
            "canonical": {},
            "conflicts": {},
            "profiles": {},
        },
        session=Session(),
    )

    result = verifier.resolve("Aspas")

    assert result["verified"] is True
    assert calls[0][0] == API_URL
    assert calls[0][1]["action"] == "query"
    assert calls[0][1]["prop"] == "revisions"
    assert "action=raw" not in calls[0][0]


def test_profile_id_is_read_only_from_the_player_infobox():
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            raw = """{{Other template
|id=wrong
}}
{{Infobox player
|history={{Team history
|id=nested
}}
|id=right
|name=Right Player
}}
"""
            return {
                "query": {
                    "pages": [
                        {
                            "title": "Right",
                            "revisions": [
                                {"slots": {"main": {"content": raw}}}
                            ],
                        }
                    ]
                }
            }

    class Session:
        def get(self, *_args, **_kwargs):
            return Response()

    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 5_000,
            "canonical": {},
            "conflicts": {},
            "profiles": {},
        },
        session=Session(),
    )

    result = verifier.resolve("right")

    assert result["verified"] is True
    assert result["canonical"] == "right"


def test_profile_requests_are_spaced_at_least_two_seconds():
    now = [100.0]
    sleeps = []
    call_times = []

    class Response:
        def __init__(self, title):
            self.title = title

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "query": {
                    "pages": [
                        {
                            "title": self.title,
                            "revisions": [{"slots": {"main": {"content": (
                                f"{{{{Infobox player\n|id={self.title.lower()}\n}}}}"
                            )}}}],
                        }
                    ]
                }
            }

    class Session:
        def get(self, _url, *, params, **_kwargs):
            call_times.append(now[0])
            return Response(params["titles"])

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    pacer = RequestPacer(
        interval_seconds=2.0,
        clock=lambda: now[0],
        sleep=sleep,
    )
    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 5_000,
            "canonical": {},
            "conflicts": {},
            "profiles": {},
        },
        session=Session(),
        pacer=pacer,
    )

    assert verifier.resolve("Aspas")["verified"] is True
    assert verifier.resolve("Sacy")["verified"] is True
    assert call_times == [100.0, 102.0]
    assert sleeps == [2.0]


def test_profile_request_budget_fails_visible_without_an_extra_call():
    calls = []

    class Response:
        def __init__(self, title):
            self.title = title

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "query": {
                    "pages": [
                        {
                            "title": self.title,
                            "revisions": [{"slots": {"main": {"content": (
                                f"{{{{Infobox player\n|id={self.title.lower()}\n}}}}"
                            )}}}],
                        }
                    ]
                }
            }

    class Session:
        def get(self, _url, *, params, **_kwargs):
            calls.append(params["titles"])
            return Response(params["titles"])

    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 5_000,
            "canonical": {},
            "conflicts": {},
            "profiles": {},
        },
        session=Session(),
        pacer=RequestPacer(interval_seconds=0),
        max_profile_requests=1,
    )

    assert verifier.resolve("Aspas")["verified"] is True
    refused = verifier.resolve("Sacy")

    assert refused["verified"] is False
    assert "rate budget" in refused["reason"]
    assert calls == ["Aspas"]


def test_missing_portal_name_uses_the_players_own_infobox_id():
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "query": {
                    "pages": [
                        {
                            "title": "Aspas",
                            "revisions": [{"slots": {"main": {"content": (
                                "{{Players Tabs}}\n{{Infobox player\n"
                                "|id=aspas\n|name=Erick Santos\n}}"
                            )}}}],
                        }
                    ]
                }
            }

    class Session:
        def get(self, url, *, params, headers, timeout):
            calls.append((url, params, headers["User-Agent"], timeout))
            return Response()

    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 5_000,
            "canonical": {},
            "conflicts": {},
            "profiles": {},
        },
        session=Session(),
    )

    result = verifier.resolve("Aspas")

    assert result == {
        "verified": True,
        "canonical": "aspas",
        "basis": "profile",
        "url": "https://liquipedia.net/valorant/Aspas",
    }
    assert len(calls) == 1


def test_profile_redirect_is_followed_to_the_infobox_id():
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "query": {
                    "redirects": [{"from": "Aspaszin", "to": "Aspas"}],
                    "pages": [
                        {
                            "title": "Aspas",
                            "revisions": [
                                {"slots": {"main": {"content": (
                                    "{{Infobox player\n|id=aspas\n}}"
                                )}}}
                            ],
                        }
                    ],
                }
            }

    class Session:
        def get(self, url, **_kwargs):
            calls.append(url)
            return Response()

    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 5_000,
            "canonical": {},
            "conflicts": {},
            "profiles": {},
        },
        session=Session(),
    )

    result = verifier.resolve("aspaszin")

    assert result["verified"] is True
    assert result["canonical"] == "aspas"
    assert result["url"] == "https://liquipedia.net/valorant/Aspas"
    assert len(calls) == 1


def test_finished_card_checks_names_without_rewriting_quoted_casing():
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "query": {
                    "pages": [
                        {
                            "title": "Aspas",
                            "revisions": [{"slots": {"main": {"content": (
                                "{{Infobox player\n|id=aspas\n|name=Erick Santos\n}}"
                            )}}}],
                        }
                    ]
                }
            }

    class Session:
        def get(self, *_args, **_kwargs):
            return Response()

    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 5_000,
            "canonical": {"tenz": "TenZ"},
            "conflicts": {},
            "profiles": {},
        },
        session=Session(),
    )
    card = {
        "_streamer": "tenz",
        "leadIn": "on Aspas joining MIBR",
        "verbatimQuote": "Aspas is one of the best players in VALORANT.",
        "tweetDraft": (
            "🎙️ TenZ 🇨🇦 on Aspas joining MIBR:\n\n"
            '"Aspas is one of the best players in VALORANT."'
        ),
    }

    verify_card_player_names(card, verifier, speaker="TenZ")

    header, quoted = card["tweetDraft"].split("\n\n", 1)
    assert "aspas" in header
    assert "Aspas" not in header
    assert quoted == '"Aspas is one of the best players in VALORANT."'
    assert card["verbatimQuote"] == "Aspas is one of the best players in VALORANT."
    checks = card["nameVerification"]["checked"]
    assert {(c["canonical"], c["basis"]) for c in checks} == {
        ("aspas", "profile"),
        ("TenZ", "portal"),
    }
    assert card["nameVerification"]["source"] == PORTAL_URL
    assert "nameUnverified" not in card


def test_stale_portal_snapshot_is_visibly_flagged_on_the_card():
    class Verifier:
        index = {
            "source": PORTAL_URL,
            "stale": True,
            "fetchedAt": "2026-09-01T08:00:00+00:00",
            "refreshError": "temporary timeout",
        }

        def resolve(self, name):
            return {
                "verified": True,
                "canonical": name,
                "basis": "portal",
                "url": PORTAL_URL,
            }

    card = {
        "leadIn": "on Asuna joining a new team",
        "verbatimQuote": "Asuna is still an incredible player.",
        "tweetDraft": "🎙️ TenZ 🇨🇦 on Asuna:\n\n\"Asuna is still incredible.\"",
    }

    verify_card_player_names(card, Verifier(), speaker="TenZ")

    assert card["nameUnverified"] is True
    assert card["nameVerification"]["stale"] is True
    assert any("cached Liquipedia" in note for note in card["_warnings"])


def test_enrichment_command_checks_names_before_writing_output(tmp_path, monkeypatch):
    batch = tmp_path / "batch.json"
    out = tmp_path / "enriched.json"
    batch.write_text(
        json.dumps(
            {
                "quotes": [
                    {
                        "_streamer": "tenz",
                        "leadIn": "on Asuna joining a new team",
                        "verbatimQuote": "Asuna is still an incredible player.",
                        "tweetDraft": (
                            "🎙️ TenZ 🇨🇦 on Asuna joining a new team:\n\n"
                            '"Asuna is still an incredible player."'
                        ),
                        "vodUrl": "https://www.twitch.tv/videos/1",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    checked = []
    seen_sessions = []
    http_session = object()

    class Requests:
        @staticmethod
        def Session():
            return http_session

    class Verifier:
        index = {"source": PORTAL_URL}

        def __init__(self, *_args, **kwargs):
            seen_sessions.append(kwargs.get("session"))

        def resolve(self, name):
            checked.append(name)
            return {
                "verified": True,
                "canonical": name,
                "basis": "portal",
                "url": PORTAL_URL,
            }

    def fake_load(*_args, **kwargs):
        seen_sessions.append(kwargs.get("session"))
        return Verifier.index

    monkeypatch.setattr(enrich_cards, "requests", Requests, raising=False)
    monkeypatch.setattr(enrich_cards, "load_or_refresh", fake_load)
    monkeypatch.setattr(enrich_cards, "LiquipediaNameVerifier", Verifier)
    monkeypatch.setattr(enrich_cards, "credit_line", lambda *_args, **_kw: "")
    monkeypatch.setattr(
        sys,
        "argv",
        ["enrich_cards.py", str(batch), "--out", str(out), "--no-images"],
    )
    editorial.load_roster.cache_clear()

    assert enrich_cards.main() == 0
    assert seen_sessions == [http_session, http_session]
    assert set(checked) == {"Asuna", "TenZ"}
    result = json.loads(out.read_text(encoding="utf-8"))["quotes"][0]
    assert {item["canonical"] for item in result["nameVerification"]["checked"]} == {
        "Asuna",
        "TenZ",
    }


def test_unverified_player_name_is_prominent_in_review_deck():
    card = {
        "_streamer": "tenz",
        "tweetDraft": "🎙️ TenZ 🇨🇦 on an uncertain player:\n\n\"A take.\"",
        "verbatimQuote": "A take.",
        "vodUrl": "https://www.twitch.tv/videos/1",
        "nameUnverified": True,
        "_warnings": [
            "NAME CHECK: Example could not be verified against Liquipedia Portal:Players"
        ],
        "images": [],
    }

    html = render_deck.build([card])

    assert "NAME CHECK" in html
    assert "card name-check" in html
    assert '"nameUnverified": true' in html


def test_successful_name_retry_clears_the_previous_name_warning():
    class Verifier:
        index = {"source": PORTAL_URL}
        works = False

        def resolve(self, name):
            if self.works:
                return {
                    "verified": True,
                    "canonical": name,
                    "basis": "profile",
                    "url": f"https://liquipedia.net/valorant/{name}",
                }
            return {
                "verified": False,
                "canonical": name,
                "basis": "unverified",
                "url": f"https://liquipedia.net/valorant/{name}",
                "reason": "temporary timeout",
            }

    card = {
        "leadIn": "on Asuna joining a new team",
        "verbatimQuote": "Asuna is still an incredible player.",
        "tweetDraft": "🎙️ Sliggy 🇬🇧 on Asuna:\n\n\"Asuna is still incredible.\"",
        "_warnings": ["keep this unrelated warning"],
    }
    verifier = Verifier()

    verify_card_player_names(card, verifier, speaker="Sliggy")
    assert card["nameUnverified"] is True
    assert any(str(note).startswith("NAME CHECK:") for note in card["_warnings"])

    verifier.works = True
    verify_card_player_names(card, verifier, speaker="Sliggy")

    assert "nameUnverified" not in card
    assert card["_warnings"] == ["keep this unrelated warning"]


def test_profile_result_survives_cache_write_failure(tmp_path, monkeypatch):
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "query": {
                    "pages": [
                        {
                            "title": "Aspas",
                            "revisions": [
                                {"slots": {"main": {"content": (
                                    "{{Infobox player\n|id=aspas\n}}"
                                )}}}
                            ],
                        }
                    ]
                }
            }

    class Session:
        def get(self, *_args, **_kwargs):
            return Response()

    def fail_write(*_args, **_kwargs):
        raise OSError("volume read-only")

    monkeypatch.setattr(liquipedia_names, "_write_json_atomic", fail_write)
    verifier = LiquipediaNameVerifier(
        {
            "source": PORTAL_URL,
            "playerCount": 5_000,
            "canonical": {},
            "conflicts": {},
            "profiles": {},
        },
        cache_path=tmp_path / "names.json",
        session=Session(),
    )

    result = verifier.resolve("aspas")

    assert result["verified"] is True
    assert result["canonical"] == "aspas"
    assert "volume read-only" in result["cacheWarning"]
