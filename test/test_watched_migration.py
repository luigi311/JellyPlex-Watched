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
