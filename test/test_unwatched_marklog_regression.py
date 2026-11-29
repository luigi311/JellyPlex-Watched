from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from conftest import settings_override

from src.jellyfin_emby import JellyfinEmby
from src.watched import (
    LibraryData,
    MediaIdentifiers,
    MediaItem,
    Series,
    WatchedStatus,
)

VIEWED = datetime(2026, 1, 1, tzinfo=UTC)


def test_unwatched_episode_write_does_not_add_marklog_entry(
    tmp_path, monkeypatch
) -> None:
    """Unwatched writes stay out of mark.log, as they did before P2.

    CI emby flow legitimately marks "The Way Out" unwatched on Jellyfin.
    Logging that write made validate_ci_marklog.py --emby see a 9th entry.
    """
    settings = settings_override(
        dryrun=False,
        generate_locations=True,
        mark_file=tmp_path / "mark.log",
    )
    adapter = object.__new__(JellyfinEmby)
    adapter.app_settings = settings
    adapter.server_settings = SimpleNamespace(name="jellyfin-test")
    adapter.server_type = "Jellyfin"
    adapter.server_name = "Jellyfin Test"
    adapter.update_partial = False

    episode = MediaItem(
        identifiers=MediaIdentifiers(
            title="The Way Out",
            locations=("S01E05.mkv",),
        ),
        status=WatchedStatus(
            completed=False,
            time=0,
            viewed_date=VIEWED,
            manually_unwatched=True,
            manual_unwatched_at=VIEWED,
        ),
    )
    series = Series(
        identifiers=MediaIdentifiers(title="Monarch", locations=("Monarch",)),
        episodes=[episode],
    )
    marked: list[object] = []

    def query(path: str, query_type: str = "get", **_kwargs):
        if query_type == "post":
            return None
        if path.startswith("/Users/"):
            return {
                "Items": [
                    {
                        "Id": "show-id",
                        "Name": "Monarch",
                        "Path": "/media/Monarch",
                    }
                ]
            }
        return {
            "Items": [
                {
                    "Id": "episode-id",
                    "Name": "The Way Out",
                    "Path": "/media/S01E05.mkv",
                    "SeriesName": "Monarch",
                    "SeasonName": "Season 1",
                    "IndexNumber": 5,
                    "UserData": {"Played": True},
                }
            ]
        }

    adapter.query = query
    monkeypatch.setattr(
        "src.jellyfin_emby.record_pending_sync",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "src.jellyfin_emby.log_marked",
        lambda *args, **kwargs: marked.append((args, kwargs)),
    )

    outcomes = adapter.update_user_watched(
        "alice",
        "alice-id",
        LibraryData(title="Shows", series=[series]),
        "Shows",
        "shows-id",
        False,
    )

    assert [outcome.status for outcome in outcomes] == ["applied"]
    assert marked == []
