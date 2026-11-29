from __future__ import annotations

from datetime import UTC, datetime

from conftest import settings_override

from src.watched import (
    MediaIdentifiers,
    MediaItem,
    Ord,
    WatchedStatus,
    compare_media_items,
    merge_mediaitem_data,
)


def _completed(tmdb_id: str | None, viewed: datetime, changed: datetime) -> MediaItem:
    return MediaItem(
        identifiers=MediaIdentifiers(
            title="The Way Out",
            scope="Monarch: Legacy of Monsters|S1",
            imdb_id="tt23787572",
            tvdb_id="10009420",
            tmdb_id=tmdb_id,
        ),
        status=WatchedStatus(
            completed=True,
            time=0,
            viewed_date=viewed,
            state_changed_at=changed,
        ),
    )


def test_completed_tie_keeps_first_item_identity() -> None:
    """A tie must not swap in a duplicate whose state_changed_at is newer.

    CI emby flow: the watched copy carries tmdb_id=4712061; the manually
    unwatched duplicate has tmdb_id=None and a newer state_changed_at. Picking
    the newer duplicate writes an extra mark.log entry for "The Way Out".
    """
    settings = settings_override()
    first = _completed(
        "4712061",
        datetime(2024, 1, 3, 4, 41, 18, tzinfo=UTC),
        datetime(2024, 1, 3, 4, 41, 18, tzinfo=UTC),
    )
    newer_duplicate = _completed(
        None,
        datetime(2024, 1, 3, 4, 41, 27, tzinfo=UTC),
        datetime(2026, 11, 29, 4, 36, 27, tzinfo=UTC),
    )

    assert compare_media_items(first, newer_duplicate, settings, 0) == Ord.TIE

    merged = merge_mediaitem_data(first, newer_duplicate, settings, 0)

    assert merged.identifiers.tmdb_id == "4712061"
