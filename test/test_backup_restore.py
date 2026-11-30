from __future__ import annotations

import shutil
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
    mediaitem_state_key,
    restore_watched_state_from_backup,
    was_previously_watched,
)


def _env(db_path: str) -> dict[str, object]:
    return {"WATCHED_STATE_DB": db_path}


def _item() -> MediaItem:
    return MediaItem(
        identifiers=MediaIdentifiers(
            title="The Backup Episode",
            locations=("/media/Shows/The Backup Episode S02E03.mkv",),
            imdb_id="tt2222222",
            tvdb_id="222222",
            tmdb_id="22222",
        ),
        status=WatchedStatus(completed=False, time=0, viewed_date=datetime.now(UTC)),
    )


def _insert_completed_row(connection: sqlite3.Connection, state_key: str) -> None:
    now = datetime.now(UTC).isoformat()
    connection.execute(
        """
        INSERT INTO media_state
        (state_key, completed, resume_ms, viewed_date, observed_at, state_changed_at)
        VALUES (?, 1, 0, ?, ?, ?)
        """,
        (state_key, now, now, now),
    )


def test_backup_and_restore_recovers_watched_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)

    db_path = str(tmp_path / ".jellyplex-watched-state.db")
    backup_path = str(tmp_path / "watched-state-backup.db")

    item = _item()
    state_key = mediaitem_state_key(item, None)

    # Initialize the schema and record a completed watched row.
    initialize_watched_state_db(_env(db_path))
    with sqlite3.connect(db_path) as connection:
        _insert_completed_row(connection, state_key)

    assert was_previously_watched(item, _env(db_path)) is True

    # Back up, then wipe the live data (simulating store corruption/loss).
    shutil.copy2(db_path, backup_path)
    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM media_state")
    assert was_previously_watched(item, _env(db_path)) is False

    # Restore through the explicit recovery entrypoint.
    restore_watched_state_from_backup(_env(db_path), backup_path)

    assert was_previously_watched(item, _env(db_path)) is True

    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT completed FROM media_state WHERE state_key = ?",
            (state_key,),
        ).fetchone()
    assert row is not None
    assert row[0] == 1


def test_restore_after_partial_schema_loss_recovers_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)

    db_path = str(tmp_path / ".jellyplex-watched-state.db")
    backup_path = str(tmp_path / "watched-state-backup.db")

    item = _item()
    state_key = mediaitem_state_key(item, None)

    initialize_watched_state_db(_env(db_path))
    with sqlite3.connect(db_path) as connection:
        _insert_completed_row(connection, state_key)

    # Back up, then drop the state table (simulating schema loss).
    shutil.copy2(db_path, backup_path)
    with sqlite3.connect(db_path) as connection:
        connection.execute("DROP TABLE media_state")

    with sqlite3.connect(db_path) as connection:
        count = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'media_state'"
        ).fetchall()
    assert count == []

    # Restore through the explicit recovery entrypoint.
    restore_watched_state_from_backup(_env(db_path), backup_path)

    assert was_previously_watched(item, _env(db_path)) is True



def test_restore_rejects_unverified_backup_without_touching_live_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A corrupt backup must be refused before the live store is replaced."""
    monkeypatch.delenv("WATCHED_STATE_DB", raising=False)

    db_path = str(tmp_path / ".jellyplex-watched-state.db")
    backup_path = str(tmp_path / "watched-state-backup.db")
    item = _item()
    state_key = mediaitem_state_key(item, None)

    initialize_watched_state_db(_env(db_path))
    with sqlite3.connect(db_path) as connection:
        _insert_completed_row(connection, state_key)
    shutil.copy2(db_path, backup_path)
    with open(backup_path, "wb") as handle:
        handle.write(b"not a sqlite database")

    with pytest.raises(ValueError, match="unverified backup"):
        restore_watched_state_from_backup(_env(db_path), backup_path)

    assert was_previously_watched(item, _env(db_path)) is True
