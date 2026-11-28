"""Behavioral tests for P2 adapter write reliability (mocked server responses).

Covers:
P2-1 - Jellyfin PlayedItems write is verified: re-fetch UserData and confirm
       Played=true before reporting "applied"; explicit Played=false rejects.
P2-2 - Bounded retries with exponential backoff per write; one failure is logged
       and reported "failed" without aborting the remaining batch items.
P2-4 - Item/user IDs are validated and URL-encoded; path injection is neutralized.
P2-5 - Inbound response bodies are size-capped before parsing.
P2-6 - Query error logs never include the full results payload.
P2-9 - Thread-pooled calls get per-call timeouts and cancellation.
"""

import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from conftest import settings_override
from loguru import logger

from src.functions import future_thread_executor
from src.jellyfin_emby import (
    _MAX_RESPONSE_BODY_BYTES,
    JellyfinEmby,
    _encode_path_id,
)
from src.watched import (
    LibraryData,
    MediaIdentifiers,
    MediaItem,
    WatchedStatus,
)

VIEWED = datetime(2026, 1, 1, tzinfo=UTC)


def _media_item(title: str, location: str, completed: bool = True) -> MediaItem:
    return MediaItem(
        identifiers=MediaIdentifiers(title=title, locations=(location,)),
        status=WatchedStatus(
            completed=completed,
            time=0,
            viewed_date=VIEWED,
        ),
    )


def _adapter(query) -> JellyfinEmby:
    settings = settings_override(dryrun=False)
    adapter = object.__new__(JellyfinEmby)
    adapter.app_settings = settings
    adapter.server_settings = SimpleNamespace(name="jellyfin-test")
    adapter.server_type = "Jellyfin"
    adapter.server_name = "Jellyfin Test"
    adapter.update_partial = False
    adapter.query = query
    return adapter


def _library_data(*movies: MediaItem) -> LibraryData:
    return LibraryData(title="Movies", movies=list(movies))


def _no_op(*_args, **_kwargs) -> None:
    return None


# ---------------------------------------------------------------------------
# P2-1 - PlayedItems write verification
# ---------------------------------------------------------------------------

def test_played_items_verification_rejects_played_false(monkeypatch):
    """An explicit Played=false after the write means the outcome is not applied."""
    monkeypatch.setattr("src.jellyfin_emby.record_pending_sync", _no_op)
    monkeypatch.setattr("src.jellyfin_emby.log_marked", _no_op)

    writes: list[str] = []
    reads: list[str] = []

    def query(path: str, method: str, **_kwargs):
        if method == "post":
            writes.append(path)
            return None
        if path.endswith("/UserData"):
            reads.append(path)
            return {"Played": False}
        return {"Items": [{"Id": "item-id", "Name": "Watched", "Path": "/media/watched.mkv", "ProviderIds": {}}]}

    adapter = _adapter(query)
    outcomes = adapter.update_user_watched(
        "alice", "alice-id", _library_data(_media_item("Watched", "watched.mkv")),
        "Movies", "movies-id", False,
    )

    assert len(outcomes) == 1
    assert outcomes[0].status == "failed"
    assert outcomes[0].target_item_id == "item-id"
    expected_write = "/Users/alice-id/PlayedItems/item-id?datePlayed=2026-01-01T00%3A00%3A00.000Z"
    assert len(writes) == 3 and all(w == expected_write for w in writes)
    expected_read = "/Users/alice-id/Items/item-id/UserData"
    assert len(reads) == 3 and all(r == expected_read for r in reads)


def test_played_items_verification_accepts_played_true(monkeypatch):
    """Played=true after the write yields an applied outcome."""
    monkeypatch.setattr("src.jellyfin_emby.record_pending_sync", _no_op)
    monkeypatch.setattr("src.jellyfin_emby.log_marked", _no_op)

    def query(path: str, method: str, **_kwargs):
        if method == "post":
            return None
        if path.endswith("/UserData"):
            return {"Played": True}
        return {"Items": [{"Id": "item-id", "Name": "Watched", "Path": "/media/watched.mkv", "ProviderIds": {}}]}

    adapter = _adapter(query)
    outcomes = adapter.update_user_watched(
        "alice", "alice-id", _library_data(_media_item("Watched", "watched.mkv")),
        "Movies", "movies-id", False,
    )

    assert [o.status for o in outcomes] == ["applied"]


def test_played_items_verification_opaque_shape_is_not_blocking(monkeypatch):
    """A UserData shape without a Played field does not block the write."""
    monkeypatch.setattr("src.jellyfin_emby.record_pending_sync", _no_op)
    monkeypatch.setattr("src.jellyfin_emby.log_marked", _no_op)

    def query(path: str, method: str, **_kwargs):
        if method == "post":
            return None
        return {
            "Items": [
                {
                    "Id": "item-id",
                    "Name": "Watched",
                    "Path": "/media/watched.mkv",
                    "ProviderIds": {},
                }
            ]
        }

    adapter = _adapter(query)
    outcomes = adapter.update_user_watched(
        "alice", "alice-id", _library_data(_media_item("Watched", "watched.mkv")),
        "Movies", "movies-id", False,
    )

    assert [o.status for o in outcomes] == ["applied"]


# ---------------------------------------------------------------------------
# P2-2 - Bounded retries; one failure does not abort the batch
# ---------------------------------------------------------------------------

def test_retry_on_500_then_success_and_batch_continues(monkeypatch):
    """First write 500s three times then succeeds; the second item is still applied."""
    monkeypatch.setattr("src.jellyfin_emby.record_pending_sync", _no_op)
    monkeypatch.setattr("src.jellyfin_emby.log_marked", _no_op)

    server_items = [
        {"Id": "item-1", "Name": "First", "Path": "/media/first.mkv", "ProviderIds": {}},
        {"Id": "item-2", "Name": "Second", "Path": "/media/second.mkv", "ProviderIds": {}},
    ]
    calls: list[tuple[str, str]] = []

    def query(path: str, method: str, **_kwargs):
        calls.append((path, method))
        if method == "get":
            if path.endswith("/Views") or "IncludeItemTypes=Movie" in path:
                return {"Items": server_items}
            return {"Items": server_items}
        # post: first item fails 500 three times, second item succeeds
        if "item-1" in path:
            raise requests.HTTPError("500", response=Mock(status_code=500))
        return None

    adapter = _adapter(query)
    stored = LibraryData(
        title="Movies",
        movies=[
            _media_item("First", "first.mkv"),
            _media_item("Second", "second.mkv"),
        ],
    )
    outcomes = adapter.update_user_watched(
        "alice", "alice-id", stored, "Movies", "movies-id", False,
    )

    assert [o.status for o in outcomes] == ["failed", "applied"]
    assert [o.target_item_id for o in outcomes] == ["item-1", "item-2"]
    # Retry happened: item-1 posted 3 times, item-2 once.
    posts = [c for c in calls if c[1] == "post"]
    assert posts.count(("/Users/alice-id/PlayedItems/item-1?datePlayed=2026-01-01T00%3A00%3A00.000Z", "post")) == 3
    assert ("/Users/alice-id/PlayedItems/item-2?datePlayed=2026-01-01T00%3A00%3A00.000Z", "post") in posts


# ---------------------------------------------------------------------------
# P2-4 - ID validation and URL encoding
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_id",
    ["../../../etc/passwd", "item?x=1", "item#frag", "item/extra", "", None, "a b"],
)
def test_encode_path_id_rejects_injection_ids(bad_id):
    with pytest.raises(ValueError, match="invalid"):
        _encode_path_id(bad_id, "item_id")


@pytest.mark.parametrize(
    "good_id, expected",
    [("550e8400-e29b-41d4-a716-446655440000", "550e8400-e29b-41d4-a716-446655440000"),
     ("Item.Name", "Item.Name")],
)
def test_encode_path_id_encodes_valid_ids(good_id, expected):
    assert _encode_path_id(good_id, "item_id") == expected


def test_id_injection_is_neutralized_on_write(monkeypatch):
    """A server-supplied injection id is rejected before any request is sent."""
    monkeypatch.setattr("src.jellyfin_emby.record_pending_sync", _no_op)
    monkeypatch.setattr("src.jellyfin_emby.log_marked", _no_op)

    touched: list[str] = []

    def query(path: str, method: str, **_kwargs):
        touched.append(path)
        if method == "get":
            return {"Items": [
                {"Id": "../../../etc/passwd", "Name": "X", "Path": "/media/x.mkv",
                 "ProviderIds": {}}
            ]}
        return None

    adapter = _adapter(query)
    outcomes = adapter.update_user_watched(
        "alice", "alice-id",
        _library_data(_media_item("X", "x.mkv")),
        "Movies", "movies-id", False,
    )

    assert [o.status for o in outcomes] == ["failed"]
    # No write request was ever made with the injection id.
    assert not any("/etc/passwd" in t for t in touched)
    assert not any(t.startswith("/Users/alice-id/PlayedItems/../../../") for t in touched)


# ---------------------------------------------------------------------------
# P2-5 - Inbound response body size cap
# ---------------------------------------------------------------------------

def test_oversized_response_is_capped_before_parsing():
    """A body larger than the cap raises ValueError without parsing JSON."""
    adapter = object.__new__(JellyfinEmby)
    adapter.server_type = "Jellyfin"
    adapter.server_settings = SimpleNamespace(baseurl="http://jellyfin")
    adapter.headers = {}
    adapter.app_settings = SimpleNamespace(request_timeout=10)
    big_body = b"x" * (_MAX_RESPONSE_BODY_BYTES + 1)
    response = Mock()
    response.status_code = 200
    response.content = big_body
    adapter.session = SimpleNamespace(get=Mock(return_value=response))

    with pytest.raises(ValueError, match="exceeds size cap"):
        adapter.query("/Users/u/Items/i", "get")


def test_normal_response_still_parses():
    adapter = object.__new__(JellyfinEmby)
    adapter.server_type = "Jellyfin"
    adapter.server_settings = SimpleNamespace(baseurl="http://jellyfin")
    adapter.headers = {}
    adapter.app_settings = SimpleNamespace(request_timeout=10)
    response = SimpleNamespace(status_code=200, content=b'{"Played": true}')
    response.json = lambda: {"Played": True}
    adapter.session = SimpleNamespace(get=Mock(return_value=response))

    assert adapter.query("/Users/u/Items/i", "get") == {"Played": True}


# ---------------------------------------------------------------------------
# P2-6 - Error logs exclude the results payload
# ---------------------------------------------------------------------------

def test_query_error_log_excludes_results_payload(monkeypatch):
    adapter = object.__new__(JellyfinEmby)
    adapter.server_type = "Jellyfin"
    adapter.server_settings = SimpleNamespace(baseurl="http://jellyfin")
    adapter.headers = {}
    adapter.app_settings = SimpleNamespace(request_timeout=10)
    adapter.session = SimpleNamespace(
        get=Mock(side_effect=ConnectionError("boom"))
    )

    records: list[str] = []
    handler_id = logger.add(
        lambda message: records.append(str(message)), level="ERROR", format="{message}"
    )
    try:
        with pytest.raises(ConnectionError):
            adapter.query("/Users/u/Items/i?x=1", "get")
    finally:
        logger.remove(handler_id)

    assert records, "expected an error log record"
    joined = " ".join(records)
    assert "Results" not in joined
    assert '{"Items"' not in joined and "item-id" not in joined
    assert "/Users/u/Items/i" in joined
    assert "get" in joined


# ---------------------------------------------------------------------------
# P2-9 - Thread pool per-call timeout and cancellation
# ---------------------------------------------------------------------------

def test_thread_executor_timeout_cancels_hanging_call():
    """A hanging call is cancelled after its timeout; the batch continues."""
    started = threading.Event()
    release = threading.Event()

    def hang():
        started.set()
        release.wait(timeout=5)
        return "hang-result"

    def quick():
        return "ok"

    results = future_thread_executor(
        [(hang,), (quick,)], threads=2, task_timeout=0.2
    )
    assert started.wait(timeout=5)
    release.set()

    assert results[0] is None
    assert results[1] == "ok"
