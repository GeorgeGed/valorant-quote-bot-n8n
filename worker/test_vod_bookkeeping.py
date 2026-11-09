"""The desk must remember its own work without the dashboard running.

Every pipeline run this week ended with:

    ingest failed: POST /api/worker/transcripts failed after 4 attempts

The cards still landed on disk, so the decks were fine and nothing looked
wrong. But results reach the database by POSTing to the Next.js dashboard, and
that is a dev server — when it is not running, the database learns nothing.

The `vods` table's newest row was from 29 August while a dozen VODs had been
processed since. That made already_processed() — the guard that stops a night
being re-downloaded and re-transcribed after the state file is cleared — dead
code that could never return True.

Two separate faults, both silent:

  * DONE_STATUSES listed ("processed", "posted", "skipped"), none of which the
    desk has ever written. The real statuses are "complete", "discovered" and
    "failed", so the lookup missed even when a row existed.
  * nothing wrote the row in the first place.

record_vod() writes straight to SQLite, which the desk owns. The dashboard
becomes a viewer rather than a dependency.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import live_watch  # noqa: E402
from live_watch import DONE_STATUSES, already_processed, record_vod  # noqa: E402

SCHEMA = """
create table streamers (
    id integer primary key,
    twitch_login text not null
);
create table vods (
    id text primary key,
    streamer_id integer not null,
    url text not null,
    title text not null,
    created_at text not null,
    duration_seconds real,
    status text not null default 'discovered',
    attempt_count integer not null default 0,
    last_error text,
    processing_started_at text,
    lease_expires_at text,
    lease_owner text,
    processed_at text,
    hours_processed real,
    transcript_uri text,
    discovered_at text not null
);
"""


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "desk.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.execute("insert into streamers (id, twitch_login) values (1, 'tenz')")
    con.commit()
    con.close()
    monkeypatch.setattr(live_watch, "DB", path)
    return path


def status_of(db_path: Path, vod_id: str) -> str | None:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = con.execute("select status from vods where id = ?",
                          (vod_id,)).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def test_a_processed_vod_is_written_to_the_database(db):
    """THE regression: the table had not gained a row since 29 August."""
    record_vod("2863596479", "tenz", "complete")
    assert status_of(db, "2863596479") == "complete"


def test_the_row_survives_the_not_null_columns(db):
    """`vods` has five NOT NULL columns with no defaults.

    The first version of record_vod inserted (id, status) only and would have
    failed on every call — silently, because it swallows sqlite3.Error.
    """
    record_vod("999", "tenz", "complete")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    row = con.execute("select url, streamer_id, discovered_at from vods "
                      "where id = '999'").fetchone()
    con.close()
    assert row is not None, "the insert failed and was swallowed"
    assert "999" in row[0]
    assert row[1] == 1, "did not resolve the streamer"


def test_a_second_call_updates_rather_than_duplicating(db):
    record_vod("123", "tenz", "complete")
    record_vod("123", "tenz", "skipped")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    count = con.execute("select count(*) from vods where id = '123'").fetchone()[0]
    con.close()
    assert count == 1
    assert status_of(db, "123") == "skipped"


def test_already_processed_now_sees_a_completed_vod(db):
    """The whole point: the guard has to be able to fire."""
    record_vod("2863596479", "tenz", "complete")
    assert already_processed("2863596479") is True


def test_already_processed_sees_a_skipped_vod(db):
    record_vod("2863522412", "inspire", "skipped")
    assert already_processed("2863522412") is True


def test_a_discovered_vod_is_not_treated_as_done(db):
    """'discovered' means the scanner saw it, not that anything happened."""
    con = sqlite3.connect(db)
    con.execute("insert into vods (id, streamer_id, url, title, created_at, "
                "status, discovered_at) values "
                "('555', 1, 'u', 't', 'now', 'discovered', 'now')")
    con.commit()
    con.close()
    assert already_processed("555") is False


def test_the_status_list_matches_what_the_desk_actually_writes():
    """The original list named three statuses the desk has never written.

    'complete' is what nightly.py writes and what record_vod writes. Leaving
    it out is why the guard was dead.
    """
    assert "complete" in DONE_STATUSES
    assert "discovered" not in DONE_STATUSES


def test_an_unknown_streamer_still_records(db):
    """A login missing from `streamers` must not lose the VOD record."""
    record_vod("777", "someone-not-in-the-db", "complete")
    assert status_of(db, "777") == "complete"


def test_a_broken_database_does_not_kill_the_run(tmp_path, monkeypatch):
    """A watcher must survive a bad DB — bookkeeping is not the job."""
    monkeypatch.setattr(live_watch, "DB", tmp_path / "nope" / "missing.db")
    record_vod("1", "tenz", "complete")  # must not raise
    assert already_processed("1") is False


def test_the_transcription_span_is_a_setting_not_a_constant():
    """6.5h was the ceiling on every VOD the desk read, and it was invisible.

    Measured on the 9 November deck: no card in any of the 14 Twitch VODs
    starts later than 6.4h in, because nothing past 6.5h is ever fetched.
    florescent streamed 19h and 4.4h was read; yayster 18.8h and 3.6h. 117h of
    VOD arrived and at most 60h could be looked at.

    The same thing had already happened at 2h — run_batch's own comment records
    it — so the lesson is that a hard-coded span ages into a ceiling nobody
    chose. It reads from VQD_SECTION_SECONDS now, keeping 6.5h as the default
    so behaviour is unchanged until someone decides otherwise.
    """
    import importlib, os
    import run_batch
    assert run_batch.Job("x", "1").section_duration == 23400
    os.environ["VQD_SECTION_SECONDS"] = "43200"
    try:
        importlib.reload(run_batch)
        assert run_batch.Job("x", "1").section_duration == 43200
    finally:
        del os.environ["VQD_SECTION_SECONDS"]
        importlib.reload(run_batch)
    assert run_batch.Job("x", "1").section_duration == 23400
