from __future__ import annotations

import tomllib
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import plexapi
import plexapi.myplex
import plexapi.server
import pytest
from conftest import settings_override

from src import plex_identity
from src.plex import Plex

ROOT = Path(__file__).resolve().parents[1]
IDENTITY_HEADERS = ("X-Plex-Product", "X-Plex-Device-Name", "X-Plex-Version")


@pytest.fixture
def plexapi_headers(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    """plexapi's shared headers, restored after the test."""
    saved = dict(plexapi.BASE_HEADERS)
    # Ignore a developer's own ~/.config/plexapi/config.ini.
    monkeypatch.setattr(plexapi.CONFIG, "data", {})
    for name in (
        "PLEXAPI_HEADER_PRODUCT",
        "PLEXAPI_HEADER_DEVICE_NAME",
        "PLEXAPI_HEADER_VERSION",
    ):
        monkeypatch.delenv(name, raising=False)
    plexapi.BASE_HEADERS.update(
        {
            "X-Plex-Product": "PlexAPI",
            "X-Plex-Device-Name": "container-hostname",
            "X-Plex-Version": plexapi.VERSION,
        }
    )
    yield plexapi.BASE_HEADERS
    plexapi.BASE_HEADERS.clear()
    plexapi.BASE_HEADERS.update(saved)


@pytest.mark.usefixtures("plexapi_headers")
def test_identity_headers_name_jellyplex_watched_and_its_version() -> None:
    with (ROOT / "pyproject.toml").open("rb") as file:
        version = tomllib.load(file)["project"]["version"]

    assert plex_identity.identity_headers() == {
        "X-Plex-Product": "JellyPlex-Watched",
        "X-Plex-Device-Name": "JellyPlex-Watched",
        "X-Plex-Version": version,
    }


@pytest.mark.usefixtures("plexapi_headers")
def test_identity_headers_leave_out_an_unknown_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(plex_identity, "_PYPROJECT", tmp_path / "missing.toml")
    plex_identity.jpw_version.cache_clear()
    try:
        assert "X-Plex-Version" not in plex_identity.identity_headers()
    finally:
        plex_identity.jpw_version.cache_clear()


def test_apply_updates_the_headers_every_plexapi_request_uses(
    plexapi_headers: dict[str, str],
) -> None:
    identifier = plexapi_headers["X-Plex-Client-Identifier"]
    provides = plexapi_headers["X-Plex-Provides"]

    plex_identity.apply_to_plexapi()

    # server.py and myplex.py import the same dict object, so they send it too.
    assert plexapi.server.BASE_HEADERS is plexapi_headers
    assert plexapi.myplex.BASE_HEADERS is plexapi_headers
    for header, value in plex_identity.identity_headers().items():
        assert plexapi_headers[header] == value
    assert plexapi_headers["X-Plex-Client-Identifier"] == identifier
    assert plexapi_headers["X-Plex-Provides"] == provides


@pytest.mark.usefixtures("plexapi_headers")
def test_identity_headers_use_plexapi_config_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLEXAPI_HEADER_DEVICE_NAME", "my-sync-box")
    monkeypatch.setattr(plexapi.CONFIG, "data", {"header": {"version": "custom-1"}})

    assert plex_identity.identity_headers() == {
        "X-Plex-Product": "JellyPlex-Watched",
        "X-Plex-Device-Name": "my-sync-box",
        "X-Plex-Version": "custom-1",
    }


def test_apply_keeps_headers_set_in_plexapi_config(
    plexapi_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLEXAPI_HEADER_DEVICE_NAME", "my-sync-box")
    plexapi_headers["X-Plex-Device-Name"] = "my-sync-box"

    plex_identity.apply_to_plexapi()

    assert plexapi_headers["X-Plex-Device-Name"] == "my-sync-box"
    assert plexapi_headers["X-Plex-Product"] == "JellyPlex-Watched"


def test_plex_adapter_applies_the_identity_before_connecting(
    plexapi_headers: dict[str, str],
) -> None:
    settings = settings_override()
    seen: dict[str, str] = {}

    def fake_login(_self, *args):
        seen.update({header: plexapi_headers[header] for header in IDENTITY_HEADERS})
        raise RuntimeError("stop after login")

    with (
        patch.object(Plex, "login", fake_login),
        pytest.raises(RuntimeError, match="stop after login"),
    ):
        Plex(settings, settings.plex[0], session=Mock())

    assert seen == plex_identity.identity_headers()
