from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from src.watched import initialize_watched_state_db, load_state_index

VIEWED = datetime(2024, 1, 1, tzinfo=UTC)


def test_legacy_state_key_source_server_is_backfilled(tmp_path) -> None:
    """Rows written before P1 carry their server in state_key, not the column.

    Without backfill the new per-server index drops these rows, so a preserved
    manual-unwatched timestamp is lost and the next cycle re-creates it with
    a brand-new timestamp. That turns the rewatch override into a millisecond
    race between two timestamps created in the same cycle.
    """
    env = {"WATCHED_STATE_DB": str(tmp_path / "state.db")}
    db_path = initialize_watched_state_db(env)
    state_key = json.dumps(
        {
            "title": "Legacy Item",
            "source_server": "jellyfin-main",
            "locations": ["legacy.mkv"],
        },
        sort_keys=True,
    )

    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM schema_version")
        connection.execute("INSERT INTO schema_version (version) VALUES (1)")
        connection.execute(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date,
                manual_unwatched_at, source_server)
               VALUES (?, 0, 0, ?, ?, NULL)""",
            (state_key, VIEWED.isoformat(), VIEWED.isoformat()),
        )

    initialize_watched_state_db(env)

    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT source_server, manual_unwatched_at FROM media_state WHERE state_key = ?",
            (state_key,),
        ).fetchone()

    assert row is not None
    assert row[0] == "jellyfin-main"
    assert row[1] == VIEWED.isoformat()

    index = load_state_index(env, "jellyfin-main")
    assert ("", "Legacy Item") in index["by_title"]
