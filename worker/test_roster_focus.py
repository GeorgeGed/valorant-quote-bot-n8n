"""Only streamers whose quotes the editor can actually fact-check.

    "ignore mixwell entirely - i cant fact check his quotes anyways, focus on
     the big name north american streamers"

The reasoning generalises past mixwell. A quote is only publishable if the
editor can confirm the speaker said it, and he cannot audit a Spanish or
Portuguese transcript by ear. That makes every non-English streamer a card he
has to take on trust — and the desk's whole design is that nothing ships on
trust.

It was also the worst-performing source in practice: mixwell's cards failed
the quality gates on broken English ("they have so much useful"), and the one
that survived carried a team name the editor had to correct by hand.

The others were removed on evidence from a live Twitch scan, not judgement:

    tarik      619h stale, streaming CS2
    aceu       180h stale, own title says "full time apex"
    sentinels  260h stale, org channel running an LCS watch party
    marved6    197h stale
    inspire    every VOD subscriber-only — detectable live, never downloadable

What is left is ten English-language channels.
"""

from __future__ import annotations

import ast
import json
import runpy
import sqlite3
import sys
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from transcribe import NON_ENGLISH_STREAMERS  # noqa: E402

DB = Path(__file__).parent.parent / "data" / "desk.db"


def _setup_roster_constants():
    source = Path(__file__).with_name("setup_roster.py").read_text()
    tree = ast.parse(source)
    roster = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "ROSTER"
                for target in node.targets)
    )
    retired = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name)
                and target.id == "REMOVED_STREAMERS"
                for target in node.targets)
    )
    return roster, retired


def test_setup_roster_keeps_tenz_and_removes_tmv():
    roster, retired = _setup_roster_constants()
    logins = {row[0] for row in roster}
    assert "tenz" in logins
    assert "thinkingmansvalo" not in logins
    assert "thinkingmansvalo" in retired


def test_setup_roster_adds_sideshow_as_a_high_priority_vct_source():
    roster, _ = _setup_roster_constants()
    assert ("sideshow", "@SideshowGaming", "high") in roster


def test_setup_roster_adds_verified_active_english_pro_sources():
    roster, _ = _setup_roster_constants()
    by_login = {login: handle for login, handle, _priority in roster}

    assert by_login["cryocells"] == "@Cryocells_"
    assert by_login["demon1"] == "@Demon1___"
    assert by_login["derrekow"] == "@DerrekOW"
    assert by_login["nats"] == "@nAts__ss"
    assert by_login["valynfps"] == "@valynfps"


def test_sideshow_source_keeps_the_exact_canonical_twitch_url():
    source = Path(__file__).with_name("setup_roster.py").read_text()
    tree = ast.parse(source)
    urls = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name)
                and target.id == "CANONICAL_TWITCH_URLS"
                for target in node.targets)
    )
    assert urls["sideshow"] == "https://www.twitch.tv/sideshow"


def _sideshow_entry() -> dict:
    from image_roster import load_merged

    roster, _ = load_merged()
    return next(
        person for person in roster["players"]
        if person.get("handle", "").casefold() == "sideshow"
    )


def test_sideshow_has_a_verified_analyst_entity():
    person = _sideshow_entry()
    assert person["verified"] is True
    assert "analyst" in person["role"].casefold()


def test_sideshow_login_resolves_to_published_casing():
    from editorial import display_handle, find_person

    person = find_person("sideshow")
    assert person is not None
    assert display_handle(person.handle) == "Sideshow"


def test_sideshow_uses_the_english_transcription_default():
    from transcribe import language_for_streamer

    assert language_for_streamer("sideshow") is None


def test_sideshow_is_in_the_vct_priority_wave_after_fns():
    from live_watch import priority_rank

    assert priority_rank("gofns") == 0
    assert priority_rank("sideshow") == 1
    assert priority_rank("sideshow") < priority_rank("s0mcs")


def test_sideshow_is_never_treated_as_a_player_image_subject():
    from editorial import named_player_handles

    assert named_player_handles("Sideshow discussed TenZ") == {"TenZ"}


def test_tenz_image_policy_excludes_the_verified_sen_jersey():
    from image_roster import load_merged

    roster, _ = load_merged()
    person = next(
        player for player in roster["players"]
        if player.get("handle", "").casefold() == "tenz"
    )
    assert person["image_not_before"] == "2025-06-01"
    assert "54405294217" in person["blocked_image_ids"]
    assert "sentinels" in person["blocked_image_terms"]
    assert "sen" in person["blocked_image_terms"]
    assert set(person["allowed_image_ids"]) == {
        "55346797444", "55149769521", "55146645877",
        "55144892177", "54953128555", "54952004017",
    }


def test_setup_roster_posts_and_reads_back_sideshow_canonical_url(
        monkeypatch):
    posted = []

    class Response:
        status = 200

        def __init__(self, body, headers=None):
            self._body = json.dumps(body).encode()
            self.headers = headers or {}

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def fake_urlopen(request, timeout=30):
        url = request.full_url
        method = request.get_method()
        if url.endswith("/api/auth/login"):
            return Response({}, {"Set-Cookie": "session=fake; Path=/"})
        if url.endswith("/api/streamers") and method == "POST":
            posted.append(json.loads(request.data.decode()))
            return Response({"ok": True})
        if url.endswith("/api/streamers") and method == "GET":
            return Response({"streamers": []})
        if "/api/worker/streamers" in url:
            return Response({"streamers": [{
                "twitchLogin": "sideshow",
                "priority": "high",
                "xHandle": "@SideshowGaming",
            }]})
        raise AssertionError((method, url))

    monkeypatch.setenv("DASHBOARD_PASSWORD", "test-only")
    monkeypatch.setenv("WORKER_INGEST_SECRET", "test-only")
    monkeypatch.setenv("DASHBOARD_BASE_URL", "http://fixture.invalid")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    script = Path(__file__).with_name("setup_roster.py")
    runpy.run_path(str(script), run_name="__main__")
    sideshow = next(row for row in posted
                    if row.get("xHandle") == "@SideshowGaming")
    assert sideshow["streamer"] == "https://www.twitch.tv/sideshow"


def test_setup_roster_fails_when_sideshow_is_missing_from_worker_readback(
        monkeypatch):
    class Response:
        status = 200

        def __init__(self, body, headers=None):
            self._body = json.dumps(body).encode()
            self.headers = headers or {}

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def fake_urlopen(request, timeout=30):
        url = request.full_url
        method = request.get_method()
        if url.endswith("/api/auth/login"):
            return Response({}, {"Set-Cookie": "session=fake; Path=/"})
        if url.endswith("/api/streamers") and method == "POST":
            return Response({"ok": True})
        if url.endswith("/api/streamers") and method == "GET":
            return Response({"streamers": []})
        if "/api/worker/streamers" in url:
            return Response({"streamers": []})
        raise AssertionError((method, url))

    monkeypatch.setenv("DASHBOARD_PASSWORD", "test-only")
    monkeypatch.setenv("WORKER_INGEST_SECRET", "test-only")
    monkeypatch.setenv("DASHBOARD_BASE_URL", "http://fixture.invalid")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    script = Path(__file__).with_name("setup_roster.py")
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(script), run_name="__main__")
    assert stopped.value.code == 2


def test_setup_roster_fails_if_worker_still_reports_removed_tmv(
        monkeypatch, tmp_path):
    class Response:
        def __init__(self, body, headers=None):
            self.status = 200
            self._body = json.dumps(body).encode()
            self.headers = headers or {}

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def fake_urlopen(request, timeout=30):
        url = request.full_url
        method = request.get_method()
        if url.endswith("/api/auth/login"):
            return Response({}, {"Set-Cookie": "session=fake; Path=/"})
        if "/api/worker/streamers" in url:
            # PATCH claimed success, but the worker truth is still stale.
            return Response({"streamers": [{
                "twitchLogin": "thinkingmansvalo",
                "priority": "high",
                "xHandle": None,
            }]})
        if url.endswith("/api/streamers") and method == "GET":
            return Response({"streamers": [{
                "id": 77, "twitchLogin": "thinkingmansvalo",
            }]})
        return Response({"active": False})

    monkeypatch.setenv("DASHBOARD_PASSWORD", "test-only")
    monkeypatch.setenv("WORKER_INGEST_SECRET", "test-only")
    monkeypatch.setenv("DASHBOARD_BASE_URL", "http://fixture.invalid")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    script = Path(__file__).with_name("setup_roster.py")
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(script), run_name="__main__")
    assert stopped.value.code == 1


def active_logins() -> set[str]:
    if not DB.exists():
        pytest.skip("no desk.db on this machine")
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        return {r[0] for r in con.execute(
            "select twitch_login from streamers where active = 1")}
    finally:
        con.close()


def test_no_non_english_streamer_is_active():
    """THE rule: the editor cannot fact-check what he cannot read."""
    active = active_logins()
    leaked = active & set(NON_ENGLISH_STREAMERS)
    assert not leaked, (
        f"{sorted(leaked)} would produce quotes the editor cannot verify")


@pytest.mark.parametrize("login", sorted(NON_ENGLISH_STREAMERS))
def test_each_known_non_english_streamer_is_off(login):
    assert login not in active_logins()


def test_the_permanently_undownloadable_streamer_is_off():
    """inspire: detectable live, never downloadable. A nightly no-op."""
    assert "inspire" not in active_logins()


@pytest.mark.parametrize("login,why", [
    ("tarik", "26 days stale, moved to CS2"),
    ("aceu", "own title says full time apex"),
    ("sentinels", "org channel, not a takes channel"),
    ("marved6", "8 days stale"),
])
def test_dead_channels_are_off(login, why):
    assert login not in active_logins(), why


def test_the_core_names_are_still_watched():
    """Removing noise must not remove the reason the desk exists."""
    active = active_logins()
    for login in ("tenz", "johnqtcs", "ardiis", "zellsis", "gofns"):
        assert login in active, f"{login} was dropped"


def test_the_roster_is_focused_not_empty():
    """A guard in both directions: not 30 channels, not three."""
    assert 6 <= len(active_logins()) <= 16


def test_the_code_excludes_non_english_even_if_the_db_says_otherwise(monkeypatch):
    """Belt and braces: a flipped DB row must not reintroduce him.

    The DB flag is a roster decision and easy to toggle by hand. The rule it
    encodes — the editor cannot verify a Spanish quote — is not a preference,
    so it is enforced where the watcher reads the list.
    """
    import live_watch

    monkeypatch.setattr(live_watch, "ensure_database", lambda: None)
    monkeypatch.setattr(
        live_watch.sqlite3, "connect",
        lambda *a, **k: _FakeConnection([("tenz",), ("mixwell",), ("sacy",)]))

    logins = live_watch.watched_logins()
    assert "tenz" in logins
    assert "mixwell" not in logins
    assert "sacy" not in logins


def test_empty_cloud_volume_seeds_roster_from_environment(tmp_path, monkeypatch):
    """A healthy Railway container must never watch zero people silently."""
    import live_watch

    monkeypatch.setattr(live_watch, "DB", tmp_path / "desk.db")
    monkeypatch.setenv(
        "TWITCH_STREAMERS",
        "gofns,zellsis,sliggytv,johnqtcs,shanks_ttv,s0mcs,tenz")

    logins = live_watch.watched_logins()

    assert set(logins) == {
        "gofns", "zellsis", "sliggytv", "johnqtcs", "shanks_ttv", "s0mcs", "tenz"}
    assert (tmp_path / "desk.db").exists()


def test_preexisting_empty_cloud_database_self_heals(tmp_path, monkeypatch):
    import live_watch

    db = tmp_path / "desk.db"
    db.touch()
    monkeypatch.setattr(live_watch, "DB", db)
    monkeypatch.setenv("TWITCH_STREAMERS", "gofns,zellsis")

    assert live_watch.watched_logins() == ["gofns", "zellsis"]


def test_cloud_environment_removal_deactivates_persisted_streamer(
        tmp_path, monkeypatch):
    import live_watch

    monkeypatch.setattr(live_watch, "DB", tmp_path / "desk.db")
    monkeypatch.setenv("TWITCH_STREAMERS", "gofns,zellsis")
    assert live_watch.watched_logins() == ["gofns", "zellsis"]

    monkeypatch.setenv("TWITCH_STREAMERS", "gofns")
    assert live_watch.watched_logins() == ["gofns"]


def test_configured_roster_survives_database_write_failure(monkeypatch):
    import live_watch

    monkeypatch.setenv("TWITCH_STREAMERS", "gofns,mixwell,sacy,tenz")

    def disk_full():
        raise live_watch.sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(live_watch, "ensure_database", disk_full)

    assert live_watch.watched_logins() == ["gofns", "tenz"]


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeConnection:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *a, **k):
        return _FakeCursor(self._rows)

    def close(self):
        pass


def test_english_is_the_default_and_needs_no_entry():
    """A new NA streamer must not need a language entry to work.

    NON_ENGLISH_STREAMERS is an exception list. If English ever had to be
    declared, forgetting it would silently pick multilingual weights.
    """
    from transcribe import language_for_streamer

    assert language_for_streamer("tenz") is None
    assert language_for_streamer("johnqtcs") is None


def test_a_non_english_streamer_still_gets_the_right_model_if_reactivated():
    """The language machinery stays correct — this is a roster decision.

    If the editor ever adds a Portuguese streamer back, the English-only model
    must still not be used on him: it degrades silently into nonsense.
    """
    from transcribe import language_for_streamer, model_for_streamer

    assert language_for_streamer("sacy") == "pt"
    assert model_for_streamer("sacy", "distil-large-v3") != "distil-large-v3"
