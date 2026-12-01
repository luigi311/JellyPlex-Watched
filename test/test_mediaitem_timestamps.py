from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from src.jellyfin_emby import get_mediaitem as get_jellyfin_emby_mediaitem
from src.plex import get_mediaitem as get_plex_mediaitem


@pytest.mark.parametrize("server_type", ["Jellyfin", "Emby"])
def test_jellyfin_emby_missing_viewed_date_uses_aware_utc(server_type):
    before = datetime.now(UTC)
    media = get_jellyfin_emby_mediaitem(
        server_type, {"Name": "Movie", "UserData": {"Played": True}}, False, False
    )

    assert media.status.viewed_date.tzinfo is UTC
    assert before <= media.status.viewed_date <= datetime.now(UTC)


def test_plex_missing_viewed_date_uses_aware_utc():
    before = datetime.now(UTC)
    media = get_plex_mediaitem(
        Mock(title="Movie", lastViewedAt=None, viewOffset=0), True, False, False
    )

    assert media.status.viewed_date.tzinfo is UTC
    assert before <= media.status.viewed_date <= datetime.now(UTC)


@pytest.mark.parametrize("server_type", ["Jellyfin", "Emby"])
def test_jellyfin_emby_parses_utc_marker_without_replacing_it(server_type):
    media = get_jellyfin_emby_mediaitem(
        server_type,
        {
            "Name": "Movie",
            "UserData": {"Played": True, "LastPlayedDate": "2026-11-04T10:20:30Z"},
        },
        False,
        False,
    )

    assert media.status.viewed_date == datetime(2026, 11, 4, 10, 20, 30, tzinfo=UTC)


@pytest.mark.parametrize("server_type", ["Jellyfin", "Emby"])
def test_jellyfin_emby_played_item_with_resume_point_is_in_progress(server_type):
    media = get_jellyfin_emby_mediaitem(
        server_type,
        {"Name": "Episode", "UserData": {"Played": True, "PlaybackPositionTicks": 25 * 60 * 10_000_000}},
        False,
        False,
    )

    assert media.status.completed is False
    assert media.status.played is True
    assert media.status.time == 25 * 60 * 1000


@pytest.mark.parametrize("server_type", ["Jellyfin", "Emby"])
def test_jellyfin_emby_played_item_with_short_position_stays_completed(server_type):
    media = get_jellyfin_emby_mediaitem(
        server_type,
        {"Name": "Episode", "UserData": {"Played": True, "PlaybackPositionTicks": 30 * 10_000_000}},
        False,
        False,
    )

    assert media.status.completed is True


def test_played_partial_beats_unplayed_partial_at_same_position():
    from conftest import settings_override

    from src.watched import (
        MediaIdentifiers,
        MediaItem,
        Ord,
        WatchedStatus,
        compare_media_items,
    )

    when = datetime(2026, 11, 28, 3, 58, tzinfo=UTC)
    played = MediaItem(
        identifiers=MediaIdentifiers(title="Episode"),
        status=WatchedStatus(completed=False, time=1_637_831, viewed_date=when, played=True),
    )
    unplayed = MediaItem(
        identifiers=MediaIdentifiers(title="Episode"),
        status=WatchedStatus(completed=False, time=1_637_831, viewed_date=when),
    )
    settings = settings_override()

    assert compare_media_items(played, unplayed, settings, 0) == Ord.A_BETTER
    assert compare_media_items(unplayed, played, settings, 0) == Ord.B_BETTER
    assert compare_media_items(played, played, settings, 0) == Ord.TIE
