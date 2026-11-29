from __future__ import annotations

from conftest import settings_override

from src.functions import normalize_name
from src.watched import (
    MediaIdentifiers,
    MediaItem,
    WatchedStatus,
    _lookup_named,
)


def test_normalize_name_strips_whitespace_before_casefold() -> None:
    assert normalize_name("  Alice  ") == "alice"
    assert normalize_name("Alice ") == "alice"


def test_lookup_named_matches_names_with_stray_whitespace() -> None:
    values = {"Alice": "admin", "Café Library": "music"}

    assert _lookup_named(values, " Alice ") == "admin"
    assert _lookup_named(values, "cafÉ library ") == "music"


def test_settings_user_fanout_ignores_stray_whitespace() -> None:
    settings = settings_override()

    assert settings.sync_targets_for_user(
        "plex-main", " ALICE ", "jellyfin-main"
    ) == [" ALICE "]
