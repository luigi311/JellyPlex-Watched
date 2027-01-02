from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import settings_override
from plexapi.myplex import MyPlexAccount

from src.jellyfin import Jellyfin
from src.plex import Plex
from src.sync_inventory import UserLibraries, fetch_watched_inventory
from src.watched import (
    LibraryData,
    MediaIdentifiers,
    MediaItem,
    UserData,
    WatchedStatus,
    WatchedUpdate,
)


def _jellyfin(**app_overrides):
    server = object.__new__(Jellyfin)
    server.app_settings = settings_override(**app_overrides)
    server.server_type = "Jellyfin"
    server.server_name = "Jellyfin"
    server.server_settings = server.app_settings.jellyfin[0]
    server.update_partial = True
    return server


def _jellyfin_item(name, item_id, *, played, ticks=0, path="/media/upload/Holiday.mp4"):
    return {
        "Name": name,
        "Id": item_id,
        "Path": path,
        "MediaSources": [{"Path": path}],
        "ProviderIds": {},
        "UserData": {
            "Played": played,
            "PlaybackPositionTicks": ticks,
            "LastPlayedDate": "2026-01-01T00:00:00Z",
        },
    }


def _media_item(title="Holiday", *, completed=True, time=0):
    return MediaItem(
        identifiers=MediaIdentifiers(title=title, locations=(f"{title}.mp4",)),
        status=WatchedStatus(
            completed=completed,
            time=time,
            viewed_date=datetime(2026, 1, 1, tzinfo=UTC),
        ),
    )


def test_get_user_libraries_includes_homevideos():
    server = _jellyfin()
    server.query = Mock(
        return_value={
            "Items": [
                {"Name": "Upload", "Id": "u", "CollectionType": "homevideos"},
                {"Name": "Movies", "Id": "m", "CollectionType": "movies"},
                {"Name": "Music", "Id": "s", "CollectionType": "music"},
            ]
        }
    )
    assert server.get_user_libraries(("alice", "a")) == {
        "Upload": "homevideos",
        "Movies": "movies",
    }


def test_get_user_libraries_fallback_infers_homevideos_from_video_items():
    server = _jellyfin()
    server.query = Mock(
        side_effect=[
            {"Items": [{"Name": "Upload", "Id": "u"}]},
            {"Items": [{"Type": "Video"}]},
        ]
    )
    assert server.get_user_libraries(("alice", "a")) == {"Upload": "homevideos"}


@pytest.mark.parametrize(
    ("item_types", "expected"),
    [
        (["Movie", "Video"], {"Mixed": "movies"}),
        (["Episode", "Video"], {"Mixed": "tvshows"}),
        (["Movie", "Episode"], {}),
        (["Movie", "Episode", "Video"], {}),
    ],
)
def test_get_user_libraries_fallback_preserves_type_with_video_items(
    item_types, expected
):
    server = _jellyfin()
    server.query = Mock(
        side_effect=[
            {"Items": [{"Name": "Mixed", "Id": "m"}]},
            {"Items": [{"Type": item_type} for item_type in item_types]},
        ]
    )
    assert server.get_user_libraries(("alice", "a")) == expected


def test_get_user_library_watched_homevideos_fetches_video_items():
    server = _jellyfin()
    server.query = Mock(
        side_effect=[
            {
                "Items": [
                    _jellyfin_item("Played", "p1", played=True),
                    _jellyfin_item("Unplayed", "u1", played=False, ticks=0),
                ]
            },
            {
                "Items": [
                    _jellyfin_item(
                        "Resumable", "r1", played=False, ticks=600_000_001
                    ),
                    _jellyfin_item("BarelyStarted", "b1", played=False, ticks=1),
                ]
            },
        ]
    )
    result = server.get_user_library_watched("alice", "a", "homevideos", "u", "Upload")
    assert result is not None
    assert [m.identifiers.title for m in result.movies] == ["Played", "Resumable"]
    assert result.series == []
    assert all("IncludeItemTypes=Video" in call.args[0] for call in server.query.call_args_list)
    assert "Filters=IsPlayed" in server.query.call_args_list[0].args[0]
    assert "Filters=IsResumable" in server.query.call_args_list[1].args[0]


@pytest.mark.parametrize("response", [None, {}, {"Items": "not-a-list"}])
def test_get_user_library_watched_homevideos_invalid_response_is_unknown(response):
    server = _jellyfin()
    server.query = Mock(return_value=response)
    assert (
        server.get_user_library_watched("alice", "a", "homevideos", "u", "Upload")
        is None
    )


def test_get_watched_dispatches_homevideos():
    server = _jellyfin()
    server.query = Mock(
        return_value={
            "Items": [
                {"Name": "Upload", "Id": "u", "CollectionType": "homevideos"}
            ]
        }
    )
    server.get_user_library_watched = Mock(return_value=LibraryData(title="Upload"))
    result = server.get_watched(
        {"alice": "a"}, ["Upload"], library_types={"Upload": "homevideos"}
    )
    assert result["alice"].libraries["Upload"].title == "Upload"
    server.get_user_library_watched.assert_called_once_with(
        "alice", "a", "homevideos", "u", "Upload"
    )


def test_update_user_watched_homevideos_writes_video_items(monkeypatch):
    monkeypatch.setattr("src.jellyfin_emby.log_marked", lambda *args, **kwargs: None)
    server = _jellyfin(dryrun=False)
    posted: list[tuple[str, dict]] = []

    def query(path, method, **kwargs):
        if method == "post":
            posted.append((path, kwargs["json"]))
            return None
        assert "IncludeItemTypes=Video" in path
        return {
            "Items": [
                _jellyfin_item("Holiday", "vid-1", played=False, path="/media/upload/Holiday.mp4")
            ]
        }

    server.query = Mock(side_effect=query)
    outcomes = server.update_user_watched(
        "alice",
        "alice-id",
        LibraryData(title="Upload", movies=[_media_item()]),
        "Upload",
        "upload-id",
        False,
        library_type="homevideos",
    )
    assert [(o.status, o.target_item_id) for o in outcomes] == [("applied", "vid-1")]
    assert posted == [
        (
            "/Users/alice-id/Items/vid-1/UserData",
            {
                "PlayCount": 1,
                "Played": True,
                "PlaybackPositionTicks": 0,
                "LastPlayedDate": "2026-01-01T00:00:00.000Z",
            },
        )
    ]


def test_update_user_watched_defaults_to_movie_item_type(monkeypatch):
    monkeypatch.setattr("src.jellyfin_emby.log_marked", lambda *args, **kwargs: None)
    server = _jellyfin(dryrun=False)

    def query(path, method, **kwargs):
        if method == "post":
            return None
        assert "IncludeItemTypes=Movie" in path
        return {
            "Items": [
                _jellyfin_item("Holiday", "mov-1", played=False, path="/media/Holiday.mp4")
            ]
        }

    server.query = Mock(side_effect=query)
    outcomes = server.update_user_watched(
        "alice",
        "alice-id",
        LibraryData(title="Movies", movies=[_media_item()]),
        "Movies",
        "movies-id",
        False,
    )
    assert [(o.status, o.target_item_id) for o in outcomes] == [("applied", "mov-1")]


def test_update_watched_passes_destination_homevideos_kind():
    server = _jellyfin()
    server.users = {"alice": "alice-id"}
    server.query = Mock(
        return_value={
            "Items": [
                {"Name": "Upload", "Id": "upload-id", "CollectionType": "homevideos"}
            ]
        }
    )
    server.update_user_watched = Mock(return_value=[])
    updates = [
        WatchedUpdate(
            source_user="alice",
            target_user="alice",
            source_library="Upload",
            target_library="Upload",
            library_data=LibraryData(title="Upload"),
        )
    ]
    Jellyfin.update_watched(server, updates, "plex-main")
    server.update_user_watched.assert_called_once()
    assert server.update_user_watched.call_args.args[3] == "Upload"
    assert server.update_user_watched.call_args.args[4] == "upload-id"
    assert server.update_user_watched.call_args.kwargs == {
        "library_type": "homevideos"
    }


def test_update_watched_infers_homevideos_without_collection_type():
    server = _jellyfin(whitelist_library_types=["clip", "homevideos"])
    server.users = {"alice": "alice-id"}
    server.query = Mock(
        side_effect=[
            {"Items": [{"Name": "Upload", "Id": "upload-id"}]},
            {"Items": [{"Type": "Video"}]},
        ]
    )
    server.update_user_watched = Mock(return_value=[])
    updates = [
        WatchedUpdate(
            source_user="alice",
            target_user="alice",
            source_library="Upload",
            target_library="Upload",
            library_data=LibraryData(title="Upload", library_type="clip"),
        )
    ]
    Jellyfin.update_watched(server, updates, "plex-main")
    server.update_user_watched.assert_called_once()
    assert server.update_user_watched.call_args.kwargs == {
        "library_type": "homevideos"
    }
    assert "ParentId=upload-id" in server.query.call_args_list[1].args[0]


def test_update_watched_inference_failure_skips_only_failed_library():
    server = _jellyfin()
    server.users = {"alice": "alice-id"}
    server.query = Mock(
        side_effect=[
            {
                "Items": [
                    {"Name": "Upload", "Id": "bad-id"},
                    {"Name": "Upload", "Id": "good-id"},
                ]
            },
            RuntimeError("inference boom"),
            {"Items": [{"Type": "Video"}]},
        ]
    )
    server.update_user_watched = Mock(return_value=[])
    updates = [
        WatchedUpdate(
            source_user="alice",
            target_user="alice",
            source_library="Upload",
            target_library="Upload",
            library_data=LibraryData(title="Upload"),
        )
    ]
    Jellyfin.update_watched(server, updates, "plex-main")
    server.update_user_watched.assert_called_once()
    assert server.update_user_watched.call_args.args[4] == "good-id"
    assert server.update_user_watched.call_args.kwargs == {
        "library_type": "homevideos"
    }


def _plex_with_sections(sections):
    server = object.__new__(Plex)
    server.plex = Mock()
    server.plex.library.sections.return_value = sections
    return server


def test_plex_get_libraries_includes_clip():
    server = _plex_with_sections(
        [
            SimpleNamespace(title="Movies", type="movie"),
            SimpleNamespace(title="Upload", type="clip"),
            SimpleNamespace(title="Music", type="artist"),
            SimpleNamespace(title="Photos", type="photo"),
        ]
    )
    assert server.get_libraries() == {"Movies": "movie", "Upload": "clip"}


def test_plex_get_user_libraries_includes_clip():
    server = _plex_with_sections(
        [SimpleNamespace(title="Upload", type="clip")]
    )
    server.admin_user = Mock(spec=MyPlexAccount)
    server.base_url = "http://plex"
    assert server.get_user_libraries(server.admin_user) == {"Upload": "clip"}


def _plex_clip(**overrides):
    values = {
        "title": "Holiday",
        "isWatched": True,
        "viewOffset": 0,
        "lastViewedAt": datetime(2026, 1, 1, tzinfo=UTC),
        "locations": ["/upload/video/Holiday.mp4"],
        "ratingKey": 42,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_plex_get_user_library_watched_clip():
    server = object.__new__(Plex)
    server.app_settings = settings_override()
    user_plex = Mock()
    section = user_plex.library.section.return_value
    section.search.side_effect = lambda **kwargs: (
        [_plex_clip()] if kwargs.get("unwatched") is False else []
    )
    result = server.get_user_library_watched(
        "alice", user_plex, SimpleNamespace(title="Upload", type="clip")
    )
    assert result is not None
    assert len(result.movies) == 1
    assert result.movies[0].identifiers.locations == ("Holiday.mp4",)
    assert result.movies[0].status.completed is True


def test_plex_update_user_watched_clip_marks_watched(monkeypatch):
    monkeypatch.setattr("src.plex.log_marked", lambda *args, **kwargs: None)
    server = object.__new__(Plex)
    server.app_settings = settings_override(dryrun=False)
    clip = _plex_clip()
    clip.markWatched = Mock()
    plex_server = Mock()
    plex_server.library.section.return_value.search.return_value = [clip]
    user = Mock(spec=MyPlexAccount, username="alice", title="Alice")
    outcomes = server.update_user_watched(
        user,
        plex_server,
        LibraryData(title="Upload", movies=[_media_item()]),
        "Upload",
        False,
    )
    assert [(o.status, o.target_item_id) for o in outcomes] == [("applied", "42")]
    clip.markWatched.assert_called_once_with()


def test_clip_homevideos_scope_allowed_by_default():
    settings = settings_override()
    assert settings.should_sync_scope(
        "alice",
        "Upload",
        "plex-main",
        "jellyfin-main",
        library_type="clip",
        target_library_type="homevideos",
    )


def test_clip_homevideos_scope_requires_whitelist_entries():
    allowed = settings_override(
        whitelist_library_types=["movie", "show", "clip", "movies", "tvshows", "homevideos"]
    )
    assert allowed.should_sync_scope(
        "alice",
        "Upload",
        "plex-main",
        "jellyfin-main",
        library_type="clip",
        target_library_type="homevideos",
    )
    movies_only = settings_override(
        whitelist_library_types=["movie", "show", "movies", "tvshows"]
    )
    assert not movies_only.should_sync_scope(
        "alice",
        "Upload",
        "plex-main",
        "jellyfin-main",
        library_type="clip",
        target_library_type="homevideos",
    )


def test_fetch_watched_inventory_preserves_homevideos_type():
    server = object.__new__(Jellyfin)
    server.get_watched = Mock(
        return_value={
            "alice": UserData(
                libraries={"Upload": LibraryData(title="Upload")}
            )
        }
    )
    result = fetch_watched_inventory(
        {server: [UserLibraries(("alice", "a"), {"Upload": "homevideos"})]}
    )
    assert (
        result[server]["alice"].libraries["Upload"].library_type == "homevideos"
    )
