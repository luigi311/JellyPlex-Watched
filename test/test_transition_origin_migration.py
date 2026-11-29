from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from src.watched import SCHEMA_VERSION, initialize_watched_state_db

VIEWED = datetime(2024, 1, 1, tzinfo=UTC)
MANUAL = datetime(2026, 11, 29, 19, 0, tzinfo=UTC)


def _seed_v2(db_path: str) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE media_state (
                state_key TEXT PRIMARY KEY,
                completed INTEGER NOT NULL,
                resume_ms INTEGER NOT NULL,
                viewed_date TEXT NOT NULL,
                manual_unwatched_at TEXT,
                observed_at TEXT NOT NULL DEFAULT '',
                state_changed_at TEXT,
                source_server TEXT
            );
            CREATE TABLE pending_sync (
                state_key TEXT NOT NULL,
                destination_server TEXT NOT NULL,
                expected_completed INTEGER NOT NULL,
                expected_resume_ms INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (state_key, destination_server)
            );
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE schema_version (version INTEGER PRIMARY KEY);
            """
        )
        connection.execute("INSERT INTO schema_version (version) VALUES (2)")
        connection.execute(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date,
                manual_unwatched_at, state_changed_at, source_server)
               VALUES (?, 0, 0, ?, ?, ?, ?)""",
            ("manual", VIEWED.isoformat(), MANUAL.isoformat(), MANUAL.isoformat(), "plex-main"),
        )
        connection.execute(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date,
                manual_unwatched_at, state_changed_at, source_server)
               VALUES (?, 1, 0, ?, NULL, ?, ?)""",
            ("propagated", VIEWED.isoformat(), MANUAL.isoformat(), "plex-main"),
        )
        connection.execute(
            """INSERT INTO pending_sync
               (state_key, destination_server, expected_completed,
                expected_resume_ms, created_at)
               VALUES (?, ?, 1, 0, ?)""",
            ("propagated", "plex-main", MANUAL.isoformat()),
        )
        connection.execute(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date,
                manual_unwatched_at, state_changed_at, source_server)
               VALUES (?, 0, 0, ?, NULL, ?, ?)""",
            ("observed", VIEWED.isoformat(), MANUAL.isoformat(), "jellyfin-main"),
        )


def test_v2_to_v3_migration_classifies_existing_state(tmp_path) -> None:
    db_path = str(tmp_path / "state.db")
    _seed_v2(db_path)
    env = {"WATCHED_STATE_DB": db_path}

    initialize_watched_state_db(env)

    with sqlite3.connect(db_path) as connection:
        rows = {
            row[0]: (row[1], row[2])
            for row in connection.execute(
                "SELECT state_key, transition_origin, user_action_at FROM media_state"
            )
        }
        version = connection.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()[0]
        count = connection.execute("SELECT count(*) FROM media_state").fetchone()[0]

    assert SCHEMA_VERSION == 3
    assert version == 3 and count == 3
    assert rows["manual"] == ("user", MANUAL.isoformat())
    assert rows["propagated"] == ("propagated", None)
    assert rows["observed"] == ("observation", None)


VIEWED = datetime(2024, 1, 1, tzinfo=UTC)
MANUAL = datetime(2026, 11, 29, 13, 9, tzinfo=UTC)
REWATCH = datetime(2026, 11, 29, 19, 15, tzinfo=UTC)


def _seed(db_path: str) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE media_state (
                state_key TEXT PRIMARY KEY,
                completed INTEGER NOT NULL,
                resume_ms INTEGER NOT NULL,
                viewed_date TEXT NOT NULL,
                manual_unwatched_at TEXT,
                observed_at TEXT NOT NULL DEFAULT '',
                state_changed_at TEXT,
                source_server TEXT
            );
            CREATE TABLE pending_sync (
                state_key TEXT NOT NULL,
                destination_server TEXT NOT NULL,
                expected_completed INTEGER NOT NULL,
                expected_resume_ms INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (state_key, destination_server)
            );
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE schema_version (version INTEGER PRIMARY KEY);
            """
        )
        connection.execute("INSERT INTO schema_version (version) VALUES (2)")
        identity = {"title": "Rewatched", "imdb_id": "tt1234568"}
        unwatched_key = json.dumps({**identity, "locations": ["old.mkv"]})
        watched_key = json.dumps({**identity, "locations": ["new.mkv"]})
        connection.execute(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date,
                manual_unwatched_at, state_changed_at, source_server)
               VALUES (?, 0, 0, ?, ?, ?, ?)""",
            (unwatched_key, VIEWED.isoformat(), MANUAL.isoformat(), MANUAL.isoformat(), "plex-main"),
        )
        connection.execute(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date,
                manual_unwatched_at, state_changed_at, source_server)
               VALUES (?, 1, 0, ?, NULL, ?, ?)""",
            (watched_key, VIEWED.isoformat(), REWATCH.isoformat(), "jellyfin-main"),
        )


def test_legacy_state_change_after_manual_unwatch_is_a_user_rewatch(tmp_path) -> None:
    db_path = str(tmp_path / "state.db")
    _seed(db_path)
    env = {"WATCHED_STATE_DB": db_path}

    initialize_watched_state_db(env)

    with sqlite3.connect(db_path) as connection:
        rows = {
            json.loads(row[0])["locations"][0]: (row[1], row[2])
            for row in connection.execute(
                "SELECT state_key, transition_origin, user_action_at FROM media_state"
            )
        }
        version = connection.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()[0]

    assert SCHEMA_VERSION == 3 and version == 3
    assert rows["old.mkv"] == ("user", MANUAL.isoformat())
    assert rows["new.mkv"] == ("user", REWATCH.isoformat())
