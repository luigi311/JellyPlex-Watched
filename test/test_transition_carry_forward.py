from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from src.watched import (
    LibraryData,
    MediaIdentifiers,
    MediaItem,
    TransitionOrigin,
    UserData,
    WatchedStatus,
    apply_manual_unwatched_state,
    initialize_watched_state_db,
    mediaitem_state_key,
)

MANUAL = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)
REWATCH = datetime(2026, 11, 29, 19, 0, tzinfo=UTC)


def test_persisted_user_origin_survives_later_cycles(tmp_path) -> None:
    item = MediaItem(
        identifiers=MediaIdentifiers(
            title="Persistent Origin", locations=("persistent.mkv",), imdb_id="tt1111111"
        ),
        status=WatchedStatus(
            completed=True, time=0, viewed_date=REWATCH
        ),
    )
    env = {"WATCHED_STATE_DB": str(tmp_path / "state.db")}
    initialize_watched_state_db(env)
    key = mediaitem_state_key(item, "Plex")
    with sqlite3.connect(env["WATCHED_STATE_DB"]) as connection:
        connection.execute(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date, manual_unwatched_at,
                observed_at, state_changed_at, source_server,
                transition_origin, user_action_at)
               VALUES (?, 1, 0, ?, ?, ?, ?, ?, 'user', ?)""",
            (
                key,
                REWATCH.isoformat(),
                MANUAL.isoformat(),
                REWATCH.isoformat(),
                REWATCH.isoformat(),
                "Plex",
                REWATCH.isoformat(),
            ),
        )

    apply_manual_unwatched_state(
        {
            "user": UserData(
                libraries={"Movies": LibraryData(title="Movies", movies=[item])}
            )
        },
        env,
        "Plex",
    )

    assert item.status.transition_origin == TransitionOrigin.user
    assert item.status.user_action_at == REWATCH


MANUAL = datetime(2026, 11, 29, 13, 0, tzinfo=UTC)
REWATCH = datetime(2026, 11, 29, 19, 0, tzinfo=UTC)


def test_user_origin_from_deleted_file_version_is_not_carried_forward(tmp_path) -> None:
    item = MediaItem(
        identifiers=MediaIdentifiers(
            title="Removed Version", locations=("new-1080p.mkv",), imdb_id="tt2222222"
        ),
        status=WatchedStatus(completed=True, time=0, viewed_date=REWATCH),
    )
    env = {"WATCHED_STATE_DB": str(tmp_path / "state.db")}
    initialize_watched_state_db(env)
    old_key = mediaitem_state_key(
        MediaItem(
            identifiers=MediaIdentifiers(
                title="Removed Version",
                locations=("old-2160p.mkv",),
                imdb_id="tt2222222",
            ),
            status=item.status,
        ),
        "Jellyfin",
    )
    with sqlite3.connect(env["WATCHED_STATE_DB"]) as connection:
        connection.execute(
            """INSERT INTO media_state
               (state_key, completed, resume_ms, viewed_date, manual_unwatched_at,
                observed_at, state_changed_at, source_server,
                transition_origin, user_action_at)
               VALUES (?, 1, 0, ?, NULL, ?, ?, ?, 'user', ?)""",
            (
                old_key,
                REWATCH.isoformat(),
                REWATCH.isoformat(),
                REWATCH.isoformat(),
                "Jellyfin",
                REWATCH.isoformat(),
            ),
        )

    apply_manual_unwatched_state(
        {
            "user": UserData(
                libraries={"Movies": LibraryData(title="Movies", movies=[item])}
            )
        },
        env,
        "Jellyfin",
    )

    assert item.status.transition_origin == TransitionOrigin.observation
