"""Reads must resolve watched state under the owning server's index."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

from conftest import settings_override

from src import jellyfin_emby as jellyfin_module
from src.jellyfin_emby import JellyfinEmby


def _adapter(name: str) -> JellyfinEmby:
    adapter = object.__new__(JellyfinEmby)
    adapter.app_settings = settings_override(dryrun=False)
    adapter.server_settings = SimpleNamespace(name=name)
    adapter.server_type = "Jellyfin"

    def query(url: str, *_args: object, **_kwargs: object) -> dict:
        if "/Items" in url:
            return {
                "Items": [
                    {
                        "Id": "movie-1",
                        "Name": "A Movie",
                        "Path": "/media/A Movie.mkv",
                        "ProviderIds": {"Imdb": "tt1234567"},
                        "UserData": {
                            "Played": False,
                            "PlaybackPositionTicks": 0,
                            "LastPlayedDate": None,
                        },
                    }
                ],
                "TotalRecordCount": 1,
            }
        raise AssertionError(f"unexpected query: {url}")

    adapter.query = query
    return adapter


def test_each_server_reads_its_own_watched_state_index(monkeypatch) -> None:
    """Two adapters must not fall back to one shared STATE_ENV identity."""
    sources: list[str | None] = []

    def fake_was_previously_watched(_item, _env, source_server=None) -> bool:
        sources.append(source_server)
        return False

    monkeypatch.setattr(
        jellyfin_module, "was_previously_watched", fake_was_previously_watched
    )

    for name in ("jellyfin-one", "jellyfin-two"):
        result = _adapter(name).get_user_library_watched(
            "alice", "user-1", "movies", "lib-1", "Movies"
        )
        assert result is not None

    assert sources == ["jellyfin-one", "jellyfin-two"]


def test_read_threshold_is_single_sourced() -> None:
    """Both read paths import the shared threshold instead of a literal."""
    source = "".join(
        inspect.getsource(method)
        for method in (
            JellyfinEmby.get_user_library_watched,
            JellyfinEmby.get_user_library_watched_for_catalog,
        )
    )
    assert "60000" not in source
    assert "60_000" not in source
    assert source.count("WATCHED_TIME_THRESHOLD_MS") >= 5
