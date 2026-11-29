from __future__ import annotations

from datetime import UTC, datetime, timedelta

from conftest import settings_override

from src.watched import (
    MediaIdentifiers,
    MediaItem,
    Ord,
    TransitionOrigin,
    WatchedStatus,
    compare_media_items,
)

NOW = datetime(2026, 11, 29, 20, 0, tzinfo=UTC)
IDS = MediaIdentifiers(title="Versioned Item", locations=("item.mkv",), imdb_id="tt1000000")


def _item(
    completed: bool,
    *,
    origin: TransitionOrigin,
    user_at: datetime | None = None,
    changed_at: datetime | None = None,
    manual: bool = False,
) -> MediaItem:
    return MediaItem(
        identifiers=IDS,
        status=WatchedStatus(
            completed=completed,
            time=0,
            viewed_date=NOW - timedelta(days=1),
            manually_unwatched=manual,
            manual_unwatched_at=user_at if manual else None,
            transition_origin=origin,
            user_action_at=user_at,
            state_changed_at=changed_at,
        ),
    )


def test_observation_transition_cannot_override_manual_unwatch() -> None:
    unwatched = _item(
        False, origin=TransitionOrigin.user, user_at=NOW, manual=True
    )
    watched = _item(
        True,
        origin=TransitionOrigin.observation,
        changed_at=NOW + timedelta(seconds=10),
    )
    settings = settings_override(version_precedence_v2=True)

    assert compare_media_items(watched, unwatched, settings, 0.0) == Ord.B_BETTER
    assert compare_media_items(unwatched, watched, settings, 0.0) == Ord.A_BETTER


def test_propagated_transition_cannot_override_manual_unwatch() -> None:
    unwatched = _item(
        False, origin=TransitionOrigin.user, user_at=NOW, manual=True
    )
    watched = _item(
        True,
        origin=TransitionOrigin.propagated,
        user_at=NOW + timedelta(seconds=10),
        changed_at=NOW + timedelta(seconds=10),
    )

    assert (
        compare_media_items(watched, unwatched, settings_override(version_precedence_v2=True), 0.0)
        == Ord.B_BETTER
    )


def test_genuine_user_rewatch_still_overrides_manual_unwatch() -> None:
    unwatched = _item(
        False, origin=TransitionOrigin.user, user_at=NOW, manual=True
    )
    watched = _item(
        True,
        origin=TransitionOrigin.user,
        user_at=NOW + timedelta(seconds=10),
        changed_at=NOW + timedelta(seconds=10),
    )

    assert (
        compare_media_items(watched, unwatched, settings_override(version_precedence_v2=True), 0.0)
        == Ord.A_BETTER
    )


def test_flag_off_keeps_legacy_timestamp_behavior() -> None:
    unwatched = _item(
        False, origin=TransitionOrigin.user, user_at=NOW, manual=True
    )
    watched = _item(
        True,
        origin=TransitionOrigin.observation,
        changed_at=NOW + timedelta(seconds=10),
    )

    assert compare_media_items(watched, unwatched, settings_override(), 0.0) == Ord.A_BETTER
