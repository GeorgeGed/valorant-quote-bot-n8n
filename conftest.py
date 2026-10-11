"""Hermetic root test data; never shipped as production state."""

from __future__ import annotations

from pathlib import Path
import sqlite3


_TEST_DB = Path(__file__).resolve().parent / "data" / "desk.db"
_CREATED_TEST_DB = False
_SEEDED_EXISTING_DB = False

_ACTIVE_STREAMERS = (
    "ardiis",
    "gofns",
    "johnqtcs",
    "s0mcs",
    "shahzam",
    "shanks_ttv",
    "sliggytv",
    "tenz",
    "zellsis",
)
_INACTIVE_STREAMERS = (
    "aceu",
    "inspire",
    "marved6",
    "mixwell",
    "sacy",
    "sentinels",
    "tarik",
    "tck10",
)


def pytest_sessionstart(session) -> None:
    """Seed only a missing or empty local test DB; never overwrite operator rows."""
    global _CREATED_TEST_DB, _SEEDED_EXISTING_DB
    existed = _TEST_DB.exists()
    _TEST_DB.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(_TEST_DB)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS streamers ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "twitch_login TEXT NOT NULL UNIQUE, "
            "active INTEGER NOT NULL DEFAULT 1, "
            "priority TEXT NOT NULL DEFAULT 'high')"
        )
        count = connection.execute("SELECT COUNT(*) FROM streamers").fetchone()[0]
        if count:
            return
        connection.executemany(
            "INSERT INTO streamers (twitch_login, active, priority) VALUES (?, ?, 'high')",
            [(login, 1) for login in _ACTIVE_STREAMERS]
            + [(login, 0) for login in _INACTIVE_STREAMERS],
        )
        connection.commit()
        _CREATED_TEST_DB = not existed
        _SEEDED_EXISTING_DB = existed
    finally:
        connection.close()


def pytest_sessionfinish(session, exitstatus) -> None:
    if _SEEDED_EXISTING_DB and _TEST_DB.exists():
        connection = sqlite3.connect(_TEST_DB)
        try:
            connection.executemany(
                "DELETE FROM streamers WHERE twitch_login = ?",
                [(login,) for login in _ACTIVE_STREAMERS + _INACTIVE_STREAMERS],
            )
            connection.commit()
        finally:
            connection.close()
        return
    if not _CREATED_TEST_DB:
        return
    _TEST_DB.unlink(missing_ok=True)
    try:
        _TEST_DB.parent.rmdir()
    except OSError:
        pass
