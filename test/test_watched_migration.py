from __future__ import annotations

import json
import os
import sqlite3

# Ensure the repository root (parent of test/) is importable as `src`.
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

_parent = Path(__file__).resolve().parents[1]
if str(_parent) not in sys.path:
    sys.path.append(str(_parent))

from src.watched import (
    MediaIdentifiers,
    MediaItem,
    WatchedStatus,
    initialize_watched_state_db,
    mediaitem_identity_key,
    mediaitem_state_key,
    was_previously_watched,
)


def _env(db_path: str, legacy_path: str | None = None) -> dict[str, object]:
    env: dict[str, object] = {"WATCHED_STATE_DB": db_path}
    if legacy_path is not None:
        env["WATCHED_STATE_FILE"] = legacy_path
    return env


def _item() -> MediaItem:
    return MediaItem(
        identifiers=MediaIdentifiers(
            title="The Test Episode",
            locations=("/media/Shows/The Test Episode S01E01.mkv",),
            imdb_id="tt1111111",
            tvdb_id="111111",
            tmdb_id="11111",
        ),
        status=WatchedStatus(completed=False, time=0, viewed_date=datetime.now(UTC)),
    )


def _write_legacy(legacy_path: str, state: dict[str, object]) -> None:
    with open(legacy_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle)


def test_legacy_json_rows_migrate_into_state_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)
    monkeypatch.delenv("WATCHED_STATE_FILE", raising=False)

    db_path = str(tmp_path / ".jellyplex-watched-state.db")
    legacy_path = str(tmp_path / ".jellyplex-watched-state.json")

    item = _item()
    state_key = mediaitem_state_key(item, None)

    _write_legacy(
        legacy_path,
        {
            state_key: {
                "completed": True,
                "time": 120_000,
                "viewed_date": "2024-01-02T03:04:05+00:00",
            },
            "unused-legacy-key": {"completed": False, "time": 0},
        },
    )

    initialize_watched_state_db(_env(db_path, legacy_path))

    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT completed, resume_ms FROM media_state WHERE state_key = ?",
            (state_key,),
        ).fetchone()
        flag = connection.execute(
            "SELECT value FROM metadata WHERE key = 'json_migrated'"
        ).fetchone()
        count = connection.execute("SELECT COUNT(*) FROM media_state").fetchone()[0]

    assert row is not None
    assert row[0] == 1
    assert row[1] == 120_000
    assert flag is not None
    assert flag[0] == "true"
    assert count == 2


def test_migration_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)
    monkeypatch.delenv("WATCHED_STATE_FILE", raising=False)

    db_path = str(tmp_path / ".jellyplex-watched-state.db")
    legacy_path = str(tmp_path / ".jellyplex-watched-state.json")

    item = _item()
    state_key = mediaitem_state_key(item, None)
    _write_legacy(legacy_path, {state_key: {"completed": True, "time": 5_000}})

    initialize_watched_state_db(_env(db_path, legacy_path))
    with sqlite3.connect(db_path) as connection:
        first_count = connection.execute(
            "SELECT COUNT(*) FROM media_state"
        ).fetchone()[0]

    # A second migration run must not duplicate or error on the already-migrated
    # legacy rows; the metadata flag short-circuits the migration.
    initialize_watched_state_db(_env(db_path, legacy_path))
    with sqlite3.connect(db_path) as connection:
        second_count = connection.execute(
            "SELECT COUNT(*) FROM media_state"
        ).fetchone()[0]

    assert first_count == second_count == 1


def test_corrupt_legacy_file_is_tolerated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)
    monkeypatch.delenv("WATCHED_STATE_FILE", raising=False)

    db_path = str(tmp_path / ".jellyplex-watched-state.db")
    legacy_path = str(tmp_path / ".jellyplex-watched-state.json")
    # Invalid JSON must not abort database initialization.
    with open(legacy_path, "w", encoding="utf-8") as handle:
        handle.write("{ not valid json")

    # Must not raise; the schema is still created and migration is skipped.
    initialize_watched_state_db(_env(db_path, legacy_path))

    assert os.path.exists(db_path)
    with sqlite3.connect(db_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert "media_state" in tables
    assert "metadata" in tables


def test_migrated_watched_row_is_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)
    monkeypatch.delenv("WATCHED_STATE_FILE", raising=False)

    db_path = str(tmp_path / ".jellyplex-watched-state.db")
    legacy_path = str(tmp_path / ".jellyplex-watched-state.json")

    item = _item()
    state_key = mediaitem_state_key(item, None)
    _write_legacy(
        legacy_path,
        {state_key: {"completed": True, "time": 900_000}},
    )

    initialize_watched_state_db(_env(db_path, legacy_path))

    assert was_previously_watched(item, _env(db_path)) is True



def _seed_v2_with_state(
    db_path: str,
    rows: list[tuple[str, int, int, str, str | None, str | None, str | None]],
    pending: list[tuple[str, str, int, int, str]],
) -> None:
    """Create a genuine v2 schema and seed it with caller-supplied rows."""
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
        connection.executemany(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date,
                manual_unwatched_at, state_changed_at, source_server)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
        connection.executemany(
            """INSERT INTO pending_sync
               (state_key, destination_server, expected_completed,
                expected_resume_ms, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            pending,
        )


def test_pending_sync_matches_server_scoped_media_state_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A v2 pending receipt must classify a v3 server-scoped row as propagated."""
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)
    db_path = str(tmp_path / ".jellyplex-watched-state.db")

    item = _item()
    # Real keys produced by the application, not hand-written JSON literals.
    identity_key = mediaitem_identity_key(item)
    scoped_key = mediaitem_state_key(item, "Plex")
    assert identity_key != scoped_key
    viewed_at = datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)

    _seed_v2_with_state(
        db_path,
        [(scoped_key, 1, 120_000, viewed_at.isoformat(), None, None, "Plex")],
        [(identity_key, "Plex", 1, 120_000, viewed_at.isoformat())],
    )

    initialize_watched_state_db(_env(db_path))

    with sqlite3.connect(db_path) as connection:
        origin, action_at = connection.execute(
            "SELECT transition_origin, user_action_at FROM media_state WHERE state_key = ?",
            (scoped_key,),
        ).fetchone()

    assert origin == "propagated"
    assert action_at is None


def test_migration_compares_mixed_naive_and_aware_timestamps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raw string order is wrong for mixed offsets; compare as UTC instants."""
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)
    db_path = str(tmp_path / ".jellyplex-watched-state.db")

    item = _item()
    unwatched_key = mediaitem_state_key(item, "Plex")
    rewatched_key = mediaitem_state_key(item, "Jellyfin")
    viewed_at = datetime(2024, 1, 1, tzinfo=UTC).isoformat()
    # 01:00+02:00 == 23:00Z; the naive 23:30 string sorts BEFORE it lexically.
    manual_at = "2024-01-02T01:00:00+02:00"
    changed_at = "2024-01-01T23:30:00"
    assert changed_at < manual_at  # lexical order says "not a rewatch"

    _seed_v2_with_state(
        db_path,
        [
            (unwatched_key, 0, 0, viewed_at, manual_at, None, "Plex"),
            (rewatched_key, 0, 0, viewed_at, None, changed_at, "Jellyfin"),
        ],
        [],
    )

    initialize_watched_state_db(_env(db_path))

    with sqlite3.connect(db_path) as connection:
        origin, action_at = connection.execute(
            "SELECT transition_origin, user_action_at FROM media_state WHERE state_key = ?",
            (rewatched_key,),
        ).fetchone()

    assert origin == "user"
    assert action_at == changed_at
