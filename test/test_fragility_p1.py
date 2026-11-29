from __future__ import annotations

import os
import sqlite3
import sys
from datetime import UTC, datetime

# Ensure the repository root (parent of test/) is importable as `src`.
current = os.path.dirname(os.path.realpath(__file__))
parent = os.path.dirname(current)
sys.path.append(parent)

from conftest import settings_override

from src.watched import (
    PARTIAL_MATCH_TOLERANCE_TICKS,
    UNWATCHED_POSITION_TOLERANCE_TICKS,
    WATCHED_TIME_THRESHOLD_MS,
    LibraryData,
    MediaIdentifiers,
    MediaItem,
    Ord,
    UserData,
    WatchedStatus,
    apply_manual_unwatched_state,
    compare_media_items,
    initialize_watched_state_db,
    load_state_index,
    mediaitem_state_key,
    merge_mediaitem_data,
    was_previously_watched,
)

VIEWED = datetime(2024, 1, 1, tzinfo=UTC)
LATER = datetime(2024, 1, 2, tzinfo=UTC)


def _item(
    title="Fragility Item",
    location="fragility.mkv",
    imdb="tt9999999",
    completed=True,
    time=0,
    source_server=None,
):
    return MediaItem(
        identifiers=MediaIdentifiers(title=title, locations=(location,), imdb_id=imdb),
        status=WatchedStatus(completed=completed, time=time, viewed_date=VIEWED),
    )


def _env(db_path: str) -> dict[str, object]:
    return {"WATCHED_STATE_DB": db_path}


def test_watched_state_constants_are_single_source() -> None:
    assert WATCHED_TIME_THRESHOLD_MS == 60_000
    assert UNWATCHED_POSITION_TOLERANCE_TICKS == 100_000_000
    assert PARTIAL_MATCH_TOLERANCE_TICKS == 10_000


def test_cross_server_state_is_isolated(tmp_path) -> None:
    """Server A's rows must never match server B's queries (P1-1 / P1-3)."""
    watched_item = _item(
        title="Plex Item", location="plex-item.mkv", imdb="tt1111111", completed=True
    )
    emby_unwatched = _item(
        title="Emby Item",
        location="emby-item.mkv",
        imdb="tt2222222",
        completed=False,
        time=0,
    )
    env = _env(str(tmp_path / "watched.db"))

    apply_manual_unwatched_state(
        {
            "user": UserData(
                libraries={"Movies": LibraryData(title="Movies", movies=[watched_item])}
            )
        },
        env,
        "Plex",
    )
    apply_manual_unwatched_state(
        {
            "user": UserData(
                libraries={
                    "Movies": LibraryData(title="Movies", movies=[emby_unwatched])
                }
            )
        },
        env,
        "Emby",
    )

    env["_watched_state_indexes"] = {
        "Plex": load_state_index(env, "Plex"),
        "Emby": load_state_index(env, "Emby"),
    }

    # Each server matches its own rows...
    assert was_previously_watched(watched_item, env, "Plex") is True
    assert was_previously_watched(emby_unwatched, env, "Emby") is True
    # ...but never the other server's rows (distinct identities).
    assert was_previously_watched(emby_unwatched, env, "Plex") is False
    assert was_previously_watched(watched_item, env, "Emby") is False


def test_source_server_column_written_and_versioned(tmp_path) -> None:
    """New rows carry source_server; the schema is versioned (P1-2 / P1-5)."""
    item = _item()
    env = _env(str(tmp_path / "watched.db"))
    state_key = mediaitem_state_key(item, "Plex")

    apply_manual_unwatched_state(
        {
            "user": UserData(
                libraries={"Movies": LibraryData(title="Movies", movies=[item])}
            )
        },
        env,
        "Plex",
    )

    db_path = initialize_watched_state_db(env)
    with sqlite3.connect(db_path) as connection:
        version = connection.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()
        row = connection.execute(
            "SELECT source_server FROM media_state WHERE state_key = ?",
            (state_key,),
        ).fetchone()
        columns = {
            row_[1] for row_ in connection.execute("PRAGMA table_info(media_state)")
        }

    assert version is not None and version[0] == 1
    assert "source_server" in columns
    assert row is not None and row[0] == "Plex"


def test_legacy_source_less_row_is_not_universal(tmp_path) -> None:
    """A legacy row without source_server is a separate namespace (P1-3)."""
    item = _item()
    env = _env(str(tmp_path / "watched.db"))
    source_less_key = mediaitem_state_key(item, None)

    db_path = initialize_watched_state_db(env)
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO media_state
            (state_key, completed, resume_ms, viewed_date,
             manual_unwatched_at, observed_at, state_changed_at, source_server)
            VALUES (?, 1, 0, ?, NULL, '', NULL, NULL)
            """,
            (source_less_key, VIEWED.isoformat()),
        )

    # With no server context it lives in the migration namespace and matches.
    assert was_previously_watched(item, env) is True
    # With a concrete server it is never a universal match for that server.
    assert was_previously_watched(item, env, "Plex") is False


def test_corrupt_state_row_is_quarantined_and_logged(tmp_path) -> None:
    """Corrupt state_key rows are logged and quarantined, other rows load (P1-6)."""
    valid_item = _item(title="Valid Item", location="valid.mkv")
    env = _env(str(tmp_path / "watched.db"))
    valid_key = mediaitem_state_key(valid_item, "Plex")

    db_path = initialize_watched_state_db(env)
    corrupt_key = "{ not valid json"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO media_state
            (state_key, completed, resume_ms, viewed_date,
             manual_unwatched_at, observed_at, state_changed_at, source_server)
            VALUES (?, 1, 0, ?, NULL, '', NULL, 'Plex')
            """,
            (corrupt_key, VIEWED.isoformat()),
        )
        connection.execute(
            """
            INSERT INTO media_state
            (state_key, completed, resume_ms, viewed_date,
             manual_unwatched_at, observed_at, state_changed_at, source_server)
            VALUES (?, 1, 0, ?, NULL, '', NULL, 'Plex')
            """,
            (valid_key, VIEWED.isoformat()),
        )

    index = load_state_index(env, "Plex")

    assert corrupt_key in index["quarantined"]
    assert valid_key in index["by_state_key"]

    # The valid row is still detectable.
    assert was_previously_watched(valid_item, env, "Plex") is True


def test_merge_tie_break_uses_recency() -> None:
    """On an explicit tie, the more recently changed state wins (P1-7)."""
    settings = settings_override()
    identifiers = MediaIdentifiers(
        title="Tie Item", locations=("tie.mkv",), imdb_id="tt8888888"
    )
    older = MediaItem(
        identifiers=identifiers,
        status=WatchedStatus(
            completed=True, time=0, viewed_date=VIEWED, state_changed_at=VIEWED
        ),
    )
    newer = MediaItem(
        identifiers=identifiers,
        status=WatchedStatus(
            completed=True, time=0, viewed_date=VIEWED, state_changed_at=LATER
        ),
    )

    assert merge_mediaitem_data(older, newer, settings, 0.0) is newer
    assert merge_mediaitem_data(newer, older, settings, 0.0) is newer

    # Without persisted transition timestamps, first-seen ordering is kept.
    stateless = MediaItem(
        identifiers=identifiers,
        status=WatchedStatus(completed=True, time=0, viewed_date=VIEWED),
    )
    assert merge_mediaitem_data(stateless, stateless, settings, 0.0) is stateless


def test_merge_tie_break_returns_compare_result() -> None:
    """compare_media_items documents Ord outcomes used by the tie-break."""
    settings = settings_override()
    identifiers = MediaIdentifiers(
        title="Ord Item", locations=("ord.mkv",), imdb_id="tt7777777"
    )
    a = MediaItem(
        identifiers=identifiers,
        status=WatchedStatus(completed=True, time=0, viewed_date=VIEWED),
    )
    b = MediaItem(
        identifiers=identifiers,
        status=WatchedStatus(completed=True, time=0, viewed_date=VIEWED),
    )
    assert compare_media_items(a, b, settings, 0.0) == Ord.TIE
