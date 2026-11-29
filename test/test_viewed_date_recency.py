from __future__ import annotations

from datetime import UTC, datetime

from conftest import settings_override

from src.watched import (
    MediaIdentifiers,
    MediaItem,
    Ord,
    WatchedStatus,
    compare_media_items,
)


def _item(title: str, time_ms: int, viewed: datetime) -> MediaItem:
    return MediaItem(
        identifiers=MediaIdentifiers(title=title),
        status=WatchedStatus(completed=False, time=time_ms, viewed_date=viewed),
    )


def test_synthetic_viewed_date_does_not_beat_real_partial_progress() -> None:
    settings = settings_override()
    real_old = datetime(2026, 11, 1, tzinfo=UTC)
    synthetic_now = datetime.now(UTC)

    partial = _item("Partial", 30_000, real_old)
    never_played = _item("Never played", 0, synthetic_now)

    assert compare_media_items(partial, never_played, settings, 30_000) == Ord.A_BETTER
    assert compare_media_items(never_played, partial, settings, 30_000) == Ord.B_BETTER
