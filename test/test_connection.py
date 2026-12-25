from unittest.mock import patch

import pytest
import requests
from conftest import settings_override
from loguru import logger

from src import connection
from src.connection import generate_server_connections
from src.emby import Emby
from src.jellyfin import Jellyfin
from src.jellyfin_emby import JellyfinEmby

FAKE_API_KEY = "x"


def three_servers():
    return settings_override(
        plex=[],
        jellyfin=[
            {
                "name": "jellyfin-main",
                "baseurl": "http://main",
                "token": FAKE_API_KEY,
                "sync_to": ["jellyfin-remote", "emby-main"],
            },
            {"name": "jellyfin-remote", "baseurl": "http://remote", "token": FAKE_API_KEY},
        ],
        emby=[{"name": "emby-main", "baseurl": "http://emby", "token": FAKE_API_KEY}],
    )


def query_with_offline_servers(*offline: str):
    def query(self, path, *_args, **_kwargs):
        if self.server_settings.name in offline:
            raise requests.ConnectionError(f"{self.server_settings.name} is offline")
        if path == "/Users":
            return [{"Name": "alice", "Id": "1"}]
        return {"ServerName": self.server_settings.name, "Version": "10.10.0"}

    return patch.object(JellyfinEmby, "query", query)


@pytest.mark.parametrize("offline", ["jellyfin-main", "jellyfin-remote", "emby-main"])
def test_unreachable_server_does_not_stop_the_others(offline):
    messages: list[str] = []
    sink = logger.add(messages.append, level="ERROR", format="{message}")
    try:
        with query_with_offline_servers(offline):
            servers = generate_server_connections(three_servers())
    finally:
        logger.remove(sink)

    names = ["jellyfin-main", "jellyfin-remote", "emby-main"]
    names.remove(offline)
    assert [server.server_settings.name for server in servers] == names
    assert any(f"Skipping server {offline}" in message for message in messages)


def test_unreachable_plex_does_not_stop_the_others():
    with (
        patch.object(connection, "Plex", side_effect=requests.ConnectionError("offline")),
        query_with_offline_servers(),
    ):
        servers = generate_server_connections(settings_override())

    assert [type(server) for server in servers] == [Jellyfin]


def test_all_servers_unreachable_fails_the_run():
    with (
        query_with_offline_servers("jellyfin-main", "jellyfin-remote", "emby-main"),
        pytest.raises(ConnectionError, match="any of the configured servers"),
    ):
        generate_server_connections(three_servers())


def test_reachable_servers_all_connect_in_order():
    with query_with_offline_servers():
        servers = generate_server_connections(three_servers())

    assert [type(server) for server in servers] == [Jellyfin, Jellyfin, Emby]
