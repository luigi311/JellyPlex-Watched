from __future__ import annotations

from datetime import UTC, datetime

from src.watched import (
    MediaIdentifiers,
    MediaItem,
    TransitionOrigin,
    WatchedStatus,
    collapse_versions,
)

VIEWED = datetime(2026, 1, 1, tzinfo=UTC)


def _movie(name: str, filename: str) -> MediaItem:
    return MediaItem(
        identifiers=MediaIdentifiers(
            title=name, locations=(filename,), imdb_id="tt1234567"
        ),
        status=WatchedStatus(completed=False, time=0, viewed_date=VIEWED),
    )


def test_2160p_is_dropped_when_1080p_exists() -> None:
    uhdp = _movie("Movie", "Movie (2020) Bluray-2160p.mkv")
    fullhd = _movie("Movie", "Movie (2020) WEBDL-1080p.mkv")

    assert collapse_versions([uhdp, fullhd]) == [fullhd]
    assert collapse_versions([fullhd, uhdp]) == [fullhd]


def test_720p_is_dropped_when_1080p_exists() -> None:
    hd = _movie("Movie", "Movie (2020) WEBDL-720p.mkv")
    fullhd = _movie("Movie", "Movie (2020) Bluray-1080p.mkv")

    assert collapse_versions([hd, fullhd]) == [fullhd]


def test_2160p_only_group_is_kept() -> None:
    uhdp = _movie("Movie", "Movie (2020) Bluray-2160p.mkv")

    assert collapse_versions([uhdp]) == [uhdp]


def test_distinct_titles_are_not_merged() -> None:
    first = _movie("First", "First (2020) 1080p.mkv")
    second = MediaItem(
        identifiers=MediaIdentifiers(
            title="Second", locations=("Second (2020) 1080p.mkv",), imdb_id="tt7654321"
        ),
        status=WatchedStatus(completed=False, time=0, viewed_date=VIEWED),
    )

    assert collapse_versions([first, second]) == [first, second]


def test_user_action_wins_over_quality() -> None:
    watched_uhd = _movie("Movie", "Movie (2020) Bluray-2160p.mkv")
    watched_uhd.status.transition_origin = TransitionOrigin.user
    watched_uhd.status.user_action_at = datetime(2026, 11, 29, tzinfo=UTC)
    fullhd = _movie("Movie", "Movie (2020) WEBDL-1080p.mkv")

    assert collapse_versions([watched_uhd, fullhd]) == [watched_uhd]
