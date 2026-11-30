# Functions for Jellyfin and Emby

from __future__ import annotations

import re
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from math import floor
from typing import Any, Literal
from urllib.parse import quote, urlencode

import requests
from loguru import logger
from packaging.version import Version, parse

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# Jellyfin/Emby item/user IDs are opaque server tokens. Anything that could
# reshape a URL path or query is rejected before interpolation.
_MAX_RESPONSE_BODY_BYTES = 20 * 1024 * 1024
_WRITE_MAX_ATTEMPTS = 3
_WRITE_BACKOFF_BASE_SECONDS = 0.5


def _encode_path_id(value: object, field: str = "id") -> str:
    """Validate a server-supplied ID and URL-encode it for path interpolation."""
    if value is None or not isinstance(value, str) or not _ID_RE.match(value):
        raise ValueError(f"invalid {field}: {value!r}")
    return quote(value, safe="")


def _read_json_body(response: requests.Response, operation: str) -> Any:
    """Parse a response body only after enforcing the inbound size cap."""
    body = response.content
    if len(body) > _MAX_RESPONSE_BODY_BYTES:
        raise ValueError(
            f"{operation} response body exceeds size cap "
            f"({len(body)} bytes > {_MAX_RESPONSE_BODY_BYTES})"
        )
    return response.json()

from src.functions import (
    filename_from_any_path,
    log_marked,
    normalize_name,
)
from src.progress import ProgressLogger
from src.settings import AppSettings, EmbySettings, JellyfinSettings
from src.watched import (
    STATE_ENV,
    WATCHED_TIME_THRESHOLD_MS,
    LibraryData,
    MediaIdentifiers,
    MediaItem,
    Series,
    UserData,
    WatchedStatus,
    WatchedUpdate,
    WatchedWriteOutcome,
    WriteOutcomeStatus,
    check_same_identifiers,
    expand_watched_updates,
    record_pending_sync,
    resulting_media_item,
    was_previously_watched,
)


def extract_identifiers_from_item(
    server_type: str,
    item: dict[str, Any],
    generate_guids: bool,
    generate_locations: bool,
) -> MediaIdentifiers:
    title = item.get("Name")
    id = None
    if not title:
        id = item.get("Id")
        logger.debug(f"{server_type}: Name not found for {id}")

    guids = {}
    if generate_guids:
        guids = {k.lower(): v for k, v in item.get("ProviderIds", {}).items()}

    locations: tuple[str, ...] = ()
    full_path: str = ""
    if generate_locations:
        if item.get("Path"):
            full_path = item["Path"]
            locations = (filename_from_any_path(full_path),)
        elif item.get("MediaSources"):
            full_paths = [x["Path"] for x in item["MediaSources"] if x.get("Path")]
            locations = tuple([filename_from_any_path(x) for x in full_paths])
            full_path = " ".join(full_paths)

    if generate_guids and not guids:
        logger.debug(
            f"{server_type}: {title if title else id} has no guids{f', locations: {full_path}' if full_path else ''}",
        )

    if generate_locations and not locations:
        logger.debug(
            f"{server_type}: {title if title else id} has no locations{f', guids: {guids}' if guids else ''}",
        )

    return MediaIdentifiers(
        title=title,
        scope=(
            f"{item.get('SeriesName')}|S{item.get('ParentIndexNumber')}"
            if item.get("Type") == "Episode"
            else None
        ),
        locations=locations,
        imdb_id=guids.get("imdb"),
        tvdb_id=guids.get("tvdb"),
        tmdb_id=guids.get("tmdb"),
    )


def get_mediaitem(
    server_type: str,
    item: dict[str, Any],
    generate_guids: bool,
    generate_locations: bool,
) -> MediaItem:
    user_data = item.get("UserData", {})
    last_played_date = user_data.get("LastPlayedDate")

    viewed_date = datetime.now(UTC)
    if last_played_date:
        viewed_date = datetime.fromisoformat(last_played_date)

    return MediaItem(
        identifiers=extract_identifiers_from_item(
            server_type, item, generate_guids, generate_locations
        ),
        status=WatchedStatus(
            completed=user_data.get("Played"),
            time=floor(user_data.get("PlaybackPositionTicks", 0) / 10000),
            viewed_date=viewed_date,
        ),
    )


class JellyfinEmby:
    @property
    def env(self) -> dict:
        return STATE_ENV

    def __init__(
        self,
        app_settings: AppSettings,
        server_settings: JellyfinSettings | EmbySettings,
        server_type: Literal["Jellyfin", "Emby"],
        headers: dict[str, str],
        partial_update_min_version: Version,
    ) -> None:
        self.app_settings: AppSettings = app_settings
        self.server_settings = server_settings

        if server_type not in ["Jellyfin", "Emby"]:
            raise ValueError(f"Server type {server_type} not supported")
        self.server_type: str = server_type
        self.headers: dict[str, str] = headers

        if not server_settings.baseurl:
            raise ValueError(f"{self.server_type} base_url not set")

        self.session = requests.Session()
        self.users: dict[str, str] = self.get_users()
        server_name = self.info(name_only=True)
        if not isinstance(server_name, str) or not server_name:
            raise ValueError(f"{self.server_type}: missing or invalid server name")
        server_version = self.info(version_only=True)
        if not isinstance(server_version, Version):
            raise TypeError(f"{self.server_type}: missing or invalid server version")
        self.server_name: str = server_name
        self.server_version: Version = server_version
        self.partial_update_min_version = partial_update_min_version
        self.update_partial: bool = self.server_version >= partial_update_min_version
        if not self.update_partial:
            logger.info(
                f"{self.server_type}: Server version {self.server_version} does not support updating playback position."
            )

    def is_partial_update_supported(self, server_version: Version) -> bool:
        """Return whether this adapter's configured version supports position writes."""
        return server_version >= self.partial_update_min_version

    def _write_with_retry(self, operation: Callable[[], Any], label: str = "write") -> None:
        """Run `operation` with bounded retries and exponential backoff.

        Transient write failures are retried up to _WRITE_MAX_ATTEMPTS times,
        doubling the wait after each attempt. The last error is raised so the
        caller can report a single "failed" outcome instead of aborting.
        """
        last_error: Exception | None = None
        for attempt in range(1, _WRITE_MAX_ATTEMPTS + 1):
            try:
                return operation()
            except Exception as error:  # noqa: BLE001 - retry on any write failure
                last_error = error
                if attempt == _WRITE_MAX_ATTEMPTS:
                    break
                delay = _WRITE_BACKOFF_BASE_SECONDS * 2 ** (attempt - 1)
                logger.warning(
                    f"{self.server_type}: {label} attempt {attempt} failed: {error}; "
                    f"retrying in {delay}s"
                )
                time.sleep(delay)
        assert last_error is not None
        raise last_error

    def query(
        self,
        query: str,
        query_type: Literal["get", "post"],
        identifiers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]] | dict[str, Any] | None:
        try:
            results = None
            response: requests.Response | None = None

            if query_type == "get":
                response = self.session.get(
                    self.server_settings.baseurl + query,
                    headers=self.headers,
                    timeout=self.app_settings.request_timeout,
                )
                if response.status_code not in [200, 204]:
                    raise requests.HTTPError(
                        f"Query failed with status {response.status_code} {response.reason}",
                        response=response,
                    )
                if response.status_code == 204:
                    results = None
                else:
                    results = _read_json_body(response, query_type.upper())

            elif query_type == "post":
                response = self.session.post(
                    self.server_settings.baseurl + query,
                    headers=self.headers,
                    json=json,
                    timeout=self.app_settings.request_timeout,
                )
                if response.status_code not in [200, 204]:
                    raise requests.HTTPError(
                        f"Query failed with status {response.status_code} {response.reason}",
                        response=response,
                    )
                if response.status_code == 204:
                    results = None
                else:
                    results = _read_json_body(response, query_type.upper())

            if results and not isinstance(results, (list, dict)):
                raise TypeError("Query result is not of type list or dict")

            # append identifiers to results
            if identifiers and isinstance(results, dict):
                results["Identifiers"] = identifiers

            return results

        except Exception as e:
            status_code = getattr(response, "status_code", None)
            logger.error(
                f"{self.server_type}: Query {query_type} {query} failed "
                f"(status={status_code}): {e}"
            )
            raise

    def _query_paginated(self, base_query: str) -> list[dict[str, Any]] | None:
        """Return every item from a paged Jellyfin/Items-style listing.

        Each page enforces `Limit` so catalog/watch fetches never materialize
        a whole library in one response; pages are followed with `StartIndex`
        until `TotalRecordCount` is reached or a short page arrives. Returns
        None when the first page is not a usable listing (keeps empty history
        distinct from an invalid response).
        """
        items: list[dict[str, Any]] = []
        start_index = 0
        page_limit = 1000
        while True:
            separator = "&" if "?" in base_query else "?"
            query = f"{base_query}{separator}Limit={page_limit}&StartIndex={start_index}"
            response = self.query(query, "get")
            if not isinstance(response, dict):
                return None
            page = response.get("Items")
            if not isinstance(page, list):
                return None if start_index == 0 else items
            items.extend(page)
            total = response.get("TotalRecordCount")
            if len(page) < page_limit or (
                isinstance(total, int) and start_index + len(page) >= total
            ):
                return items
            start_index += len(page)

    def info(
        self, name_only: bool = False, version_only: bool = False
    ) -> str | Version | None:
        try:
            query_string = "/System/Info/Public"

            response = self.query(query_string, "get")

            if response and isinstance(response, dict):
                if name_only:
                    return response.get("ServerName")
                elif version_only:
                    version = response.get("Version")
                    if not isinstance(version, str) or not version:
                        raise ValueError(
                            f"{self.server_type}: missing or invalid server version"
                        )
                    return parse(version)

                return f"{self.server_type} {response.get('ServerName')}: {response.get('Version')}"
            else:
                return None

        except Exception as e:
            logger.error(f"{self.server_type}: Get server name failed {e}")
            raise

    def get_users(self) -> dict[str, str]:
        try:
            users: dict[str, str] = {}

            query_string = "/Users"
            response = self.query(query_string, "get")

            if response and isinstance(response, list):
                for user in response:
                    users[user["Name"]] = user["Id"]

            return users
        except Exception as e:
            logger.error(f"{self.server_type}: Get users failed {e}")
            raise

    def get_libraries(self) -> dict[str, str]:
        libraries: dict[str, str] = {}
        for user in self.users.items():
            try:
                libraries.update(self.get_user_libraries(user))
            except Exception as error:  # noqa: BLE001 - Keep SDK discovery failures isolated to one user.
                logger.warning(
                    "Skipping library discovery for user {} ({})",
                    user[0], type(error).__name__,
                )
        return libraries

    def get_user_libraries(self, user: tuple[str, str]) -> dict[str, str]:
        """Return supported libraries visible to this specific user."""
        user_name, user_id = user
        libraries: dict[str, str] = {}
        user_libraries = self.query(f"/Users/{user_id}/Views", "get")

        if not user_libraries or not isinstance(user_libraries, dict):
            logger.error(
                f"{self.server_type}: Failed to get libraries for {user_name}"
            )
            return libraries

        logger.debug(
            f"{self.server_type}: All Libraries for {user_name} {[library.get('Name') for library in user_libraries.get('Items', [])]}"
        )

        for library in user_libraries.get("Items", []):
            library_title = library.get("Name")
            library_type = library.get("CollectionType")

            # If collection type is not set, fallback based on media files
            if not library_type:
                library_id = library.get("Id")
                # Get first 100 items in library
                library_items = self.query(
                    f"/Users/{user_id}/Items"
                    + f"?ParentId={library_id}&Recursive=True&excludeItemTypes=Folder&limit=100",
                    "get",
                )

                if not library_items or not isinstance(library_items, dict):
                    logger.debug(
                        f"{self.server_type}: Failed to get library items for {user_name} {library_title}"
                    )
                    continue

                all_types = {
                    x.get("Type") for x in library_items.get("Items", [])
                }
                types = {x for x in all_types if x in ["Movie", "Episode"]}

                if len(types) != 1:
                    logger.debug(
                        f"{self.server_type}: Skipping Library {library_title} didn't find just a single type, found {all_types}",
                    )
                    continue

                library_type = types.pop()

                library_type = (
                    "movies" if library_type == "Movie" else "tvshows"
                )

            if library_type not in ["movies", "tvshows"]:
                logger.debug(
                    f"{self.server_type}: Skipping Library {library_title} found type {library_type}",
                )
                continue

            libraries[library_title] = library_type

        return libraries

    def get_user_library_sizes(
        self, user: tuple[str, str], libraries: dict[str, str]
    ) -> dict[str, int]:
        _user_name, user_id = user
        response = self.query(f"/Users/{user_id}/Views", "get")
        if not isinstance(response, dict) or not isinstance(
            response.get("Items"), list
        ):
            return {}

        views = {
            normalize_name(library.get("Name", "")): library
            for library in response["Items"]
        }
        sizes: dict[str, int] = {}
        for title, library_type in libraries.items():
            library = views.get(normalize_name(title))
            if not library or not library.get("Id"):
                continue
            item_type = "Movie" if library_type == "movies" else "Series"
            query = urlencode(
                {
                    "ParentId": library["Id"],
                    "Recursive": "True",
                    "IncludeItemTypes": item_type,
                    "Limit": 1,
                }
            )
            result = self.query(f"/Users/{user_id}/Items?{query}", "get")
            if not isinstance(result, dict):
                continue
            size = result.get("TotalRecordCount")
            if isinstance(size, int) and size >= 0:
                sizes[title] = size
        return sizes

    def get_user_library_catalog(
        self,
        user: tuple[str, str],
        library_title: str,
        library_type: Literal["movies", "tvshows"],
    ) -> LibraryData | None:
        _user_name, user_id = user
        views = self.query(f"/Users/{user_id}/Views", "get")
        if not isinstance(views, dict) or not isinstance(views.get("Items"), list):
            return None
        library = next(
            (
                item
                for item in views["Items"]
                if normalize_name(item.get("Name", "")) == normalize_name(library_title)
            ),
            None,
        )
        if library is None or not library.get("Id"):
            return None
        library_id = library["Id"]
        catalog = LibraryData(title=library_title)
        if library_type == "movies":
            items = self._query_paginated(
                f"/Users/{user_id}/Items"
                + f"?ParentId={library_id}&IncludeItemTypes=Movie&CollapseBoxSetItems=false&Recursive=True&Fields=ProviderIds,Path,UserData,UserDataLastPlayedData"
            )
            if items is None:
                return None
            progress = ProgressLogger(
                self.server_settings.name,
                f"Building media catalog for {library_title} movies",
                len(items),
            )
            progress.update(0)
            for index, item in enumerate(items, start=1):
                if item.get("Path") or item.get("MediaSources"):
                    catalog.movies.append(
                        get_mediaitem(
                            self.server_type,
                            item,
                            self.app_settings.generate_guids,
                            self.app_settings.generate_locations,
                        )
                    )
                progress.update(index)
            return catalog

        shows = self._query_paginated(
            f"/Users/{user_id}/Items"
            + f"?ParentId={library_id}&isPlaceHolder=false&IncludeItemTypes=Series&Recursive=True&Fields=ProviderIds,Path"
        )
        if shows is None:
            return None
        progress = ProgressLogger(
            self.server_settings.name,
            f"Building media catalog for {library_title} shows",
            len(shows),
        )
        progress.update(0)
        for index, show in enumerate(shows, start=1):
            episodes_response = self.query(
                f"/Shows/{show.get('Id')}/Episodes"
                + f"?userId={user_id}&isPlaceHolder=false&Fields=ProviderIds,Path,UserData,UserDataLastPlayedDate",
                "get",
            )
            if not isinstance(episodes_response, dict) or not isinstance(
                episodes_response.get("Items"), list
            ):
                return None
            episodes = [
                get_mediaitem(
                    self.server_type,
                    episode,
                    self.app_settings.generate_guids,
                    self.app_settings.generate_locations,
                )
                for episode in episodes_response["Items"]
                if episode.get("Path") or episode.get("MediaSources")
            ]
            catalog.series.append(
                Series(
                    identifiers=extract_identifiers_from_item(
                        self.server_type,
                        show,
                        self.app_settings.generate_guids,
                        self.app_settings.generate_locations,
                    ),
                    episodes=episodes,
                )
            )
            progress.update(index)
        return catalog

    def get_user_library_watched_for_catalog(
        self,
        user_name: str,
        user_id: str,
        library_type: Literal["movies", "tvshows"],
        library_id: str,
        library_title: str,
        catalog: LibraryData,
    ) -> LibraryData | None:
        watched = LibraryData(title=library_title)

        logger.info(
            "{} [{}]: Generating catalog-scoped watched state for {} "
            "in library {}",
            self.server_type,
            self.server_settings.name,
            user_name,
            library_title,
        )

        def search_items(
            identifiers: MediaIdentifiers,
            item_type: Literal["Movie", "Series"],
        ) -> list[dict[str, Any]] | None:
            if not identifiers.title:
                return []
            query = urlencode(
                {
                    "ParentId": library_id,
                    "SearchTerm": identifiers.title,
                    "IncludeItemTypes": item_type,
                    "Recursive": "True",
                    "Fields": "ProviderIds,Path,UserData,UserDataLastPlayedDate",
                }
            )
            response = self.query(f"/Users/{user_id}/Items?{query}", "get")
            if not isinstance(response, dict) or not isinstance(
                response.get("Items"), list
            ):
                return None
            return [
                item
                for item in response["Items"]
                if check_same_identifiers(
                    identifiers,
                    extract_identifiers_from_item(
                        self.server_type,
                        item,
                        self.app_settings.generate_guids,
                        self.app_settings.generate_locations,
                    ),
                )
            ]

        try:
            if library_type == "movies":
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Matching catalog movies in {library_title}",
                    len(catalog.movies),
                )
                progress.update(0)
                for index, expected in enumerate(catalog.movies, start=1):
                    matches = search_items(expected.identifiers, "Movie")
                    if matches is None:
                        return None
                    for item in matches:
                        if item.get("UserData"):
                            media = get_mediaitem(
                                self.server_type,
                                item,
                                self.app_settings.generate_guids,
                                self.app_settings.generate_locations,
                            )
                        else:
                            media = MediaItem(
                                identifiers=extract_identifiers_from_item(
                                    self.server_type,
                                    item,
                                    self.app_settings.generate_guids,
                                    self.app_settings.generate_locations,
                                ),
                                status=WatchedStatus(
                                    completed=False,
                                    time=0,
                                    viewed_date=datetime.now(UTC),
                                ),
                            )
                        if (
                            not (
                                media.status.completed
                                or media.status.time >= WATCHED_TIME_THRESHOLD_MS
                                or was_previously_watched(media, self.env, self.server_settings.name)
                            )
                        ):
                            media = media.model_copy(
                                update={
                                    "status": media.status.model_copy(
                                        update={"completed": False, "time": 0}
                                    )
                                }
                            )
                        watched.movies.append(media)
                    progress.update(index)
                return watched

            progress = ProgressLogger(
                self.server_settings.name,
                f"Matching catalog shows in {library_title}",
                len(catalog.series),
            )
            progress.update(0)
            for index, expected_show in enumerate(catalog.series, start=1):
                logger.debug(
                    "{} [{}]: Matching catalog show {}/{}: {}",
                    self.server_type,
                    self.server_settings.name,
                    index,
                    len(catalog.series),
                    expected_show.identifiers.title,
                )
                matched_shows = search_items(expected_show.identifiers, "Series")
                if matched_shows is None:
                    return None
                matched_episode_count = 0
                watched_episode_count = 0
                for show in matched_shows:
                    episodes_response = self.query(
                        f"/Shows/{show.get('Id')}/Episodes"
                        + f"?userId={user_id}&isPlaceHolder=false&Fields=ProviderIds,Path,UserData,UserDataLastPlayedDate",
                        "get",
                    )
                    if not isinstance(episodes_response, dict) or not isinstance(
                        episodes_response.get("Items"), list
                    ):
                        return None
                    for episode in episodes_response["Items"]:
                        episode_identifiers = extract_identifiers_from_item(
                            self.server_type,
                            episode,
                            self.app_settings.generate_guids,
                            self.app_settings.generate_locations,
                        )
                        if not any(
                            check_same_identifiers(
                                expected_episode.identifiers,
                                episode_identifiers,
                            )
                            for expected_episode in expected_show.episodes
                        ):
                            continue
                        matched_episode_count += 1
                        if episode.get("UserData"):
                            episode_item = get_mediaitem(
                                self.server_type,
                                episode,
                                self.app_settings.generate_guids,
                                self.app_settings.generate_locations,
                            )
                        else:
                            episode_item = MediaItem(
                                identifiers=episode_identifiers,
                                status=WatchedStatus(
                                    completed=False,
                                    time=0,
                                    viewed_date=datetime.now(UTC),
                                ),
                            )
                        if (
                            episode_item.status.completed
                            or episode_item.status.time >= WATCHED_TIME_THRESHOLD_MS
                        ):
                            watched_episode_count += 1
                        if (
                            not (
                                episode_item.status.completed
                                or episode_item.status.time >= WATCHED_TIME_THRESHOLD_MS
                                or was_previously_watched(episode_item, self.env, self.server_settings.name)
                            )
                        ):
                            episode_item = episode_item.model_copy(
                                update={
                                    "status": episode_item.status.model_copy(
                                        update={"completed": False, "time": 0}
                                    )
                                }
                            )
                        matched_series = next(
                            (
                                series
                                for series in watched.series
                                if check_same_identifiers(
                                    series.identifiers,
                                    extract_identifiers_from_item(
                                        self.server_type,
                                        show,
                                        self.app_settings.generate_guids,
                                        self.app_settings.generate_locations,
                                    ),
                                )
                            ),
                            None,
                        )
                        if matched_series is None:
                            matched_series = Series(
                                identifiers=extract_identifiers_from_item(
                                    self.server_type,
                                    show,
                                    self.app_settings.generate_guids,
                                    self.app_settings.generate_locations,
                                )
                            )
                            watched.series.append(matched_series)
                        matched_series.episodes.append(episode_item)
                logger.debug(
                    "{} [{}]: Catalog show {} matched {} server shows and "
                    "{}/{} episodes ({} watched or partially watched)",
                    self.server_type,
                    self.server_settings.name,
                    expected_show.identifiers.title,
                    len(matched_shows),
                    matched_episode_count,
                    len(expected_show.episodes),
                    watched_episode_count,
                )
                progress.update(index)
            return watched
        except Exception as error:  # noqa: BLE001
            logger.error(
                "{} [{}]: Failed catalog-scoped watched fetch for {} in "
                "library {} ({})",
                self.server_type,
                self.server_settings.name,
                user_name,
                library_title,
                type(error).__name__,
            )
            return None

    def get_user_library_watched(
        self,
        user_name: str,
        user_id: str,
        library_type: Literal["movies", "tvshows"],
        library_id: str,
        library_title: str,
    ) -> LibraryData | None:
        user_name = normalize_name(user_name)
        try:
            logger.info(
                "{} [{}]: Generating watched for {} in library {}",
                self.server_type,
                self.server_settings.name,
                user_name,
                library_title,
            )
            watched = LibraryData(title=library_title)

            # Movies
            if library_type == "movies":
                movie_items = self._query_paginated(
                    f"/Users/{user_id}/Items"
                    + f"?ParentId={library_id}&IncludeItemTypes=Movie&CollapseBoxSetItems=false&Recursive=True&Fields=ItemCounts,ProviderIds,Path,UserData,UserDataLastPlayedDate"
                )
                if movie_items is None:
                    return None
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Building watched list for {library_title} movies",
                    len(movie_items),
                )
                progress.update(0)

                for index, movie in enumerate(movie_items, start=1):
                    # Skip if theres no user data which means the movie has not been watched
                    if not movie.get("UserData"):
                        progress.update(index)
                        continue

                    # Skip if theres no media tied to the movie
                    if not movie.get("MediaSources") and not movie.get("Path"):
                        progress.update(index)
                        continue

                    movie_item = get_mediaitem(
                        self.server_type,
                        movie,
                        self.app_settings.generate_guids,
                        self.app_settings.generate_locations,
                    )
                    if (
                        movie_item.status.completed
                        or movie_item.status.time >= WATCHED_TIME_THRESHOLD_MS
                        or was_previously_watched(movie_item, self.env, self.server_settings.name)
                    ):
                        watched.movies.append(movie_item)
                    progress.update(index)

            # TV Shows
            if library_type == "tvshows":
                # Retrieve a list of watched TV shows
                all_shows = self._query_paginated(
                    f"/Users/{user_id}/Items"
                    + f"?ParentId={library_id}&isPlaceHolder=false&IncludeItemTypes=Series&Recursive=True&Fields=ProviderIds,Path,RecursiveItemCount"
                )
                if all_shows is None:
                    logger.debug(
                        f"{self.server_type}: Failed to get shows for {user_name} in {library_title}"
                    )
                    return None

                # Retrieve watched, partially watched, and previously tracked episodes.
                shows = all_shows
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Building watched list for {library_title} shows",
                    len(shows),
                )
                progress.update(0)
                for index, show in enumerate(shows, start=1):
                    show_name = show.get("Name")
                    show_guids = {
                        k.lower(): v for k, v in show.get("ProviderIds", {}).items()
                    }
                    show_locations = (
                        (filename_from_any_path(show["Path"]),)
                        if show.get("Path")
                        else ()
                    )

                    show_episodes = self.query(
                        f"/Shows/{show.get('Id')}/Episodes"
                        + f"?userId={user_id}&isPlaceHolder=false&Fields=ProviderIds,Path,UserData,UserDataLastPlayedDate",
                        "get",
                    )

                    if not isinstance(show_episodes, dict) or not isinstance(show_episodes.get("Items"), list):
                        logger.debug(
                            f"{self.server_type}: Failed to get episodes for {user_name} {library_title} {show_name}"
                        )
                        return None

                    # Iterate through the episodes
                    # Create a list to store the episodes
                    episode_mediaitem = []
                    for episode in show_episodes.get("Items", []):
                        if not episode.get("UserData"):
                            continue

                        if not episode.get("MediaSources") and not episode.get("Path"):
                            continue

                        episode_item = get_mediaitem(
                            self.server_type,
                            episode,
                            self.app_settings.generate_guids,
                            self.app_settings.generate_locations,
                        )
                        if (
                            episode_item.status.completed
                            or episode_item.status.time >= WATCHED_TIME_THRESHOLD_MS
                            or was_previously_watched(episode_item, self.env, self.server_settings.name)
                        ):
                            episode_mediaitem.append(episode_item)

                    if episode_mediaitem:
                        watched.series.append(
                            Series(
                                identifiers=MediaIdentifiers(
                                    title=show.get("Name"),
                                    locations=show_locations,
                                    imdb_id=show_guids.get("imdb"),
                                    tvdb_id=show_guids.get("tvdb"),
                                    tmdb_id=show_guids.get("tmdb"),
                                ),
                                episodes=episode_mediaitem,
                            )
                        )
                    progress.update(index)

            return watched
        except Exception as e:  # noqa: BLE001 - A failed library fetch must remain unknown.
            logger.error(
                "{} [{}]: Failed to get watched for {} in library {}: {}",
                self.server_type,
                self.server_settings.name,
                user_name,
                library_title,
                e,
            )

            logger.error(traceback.format_exc())
            return None

    def get_watched(
        self,
        users: dict[str, str],
        sync_libraries: list[str],
        users_watched: dict[str, UserData] | None = None,
        *,
        library_types: dict[str, str] | None = None,
        catalogs: dict[str, LibraryData] | None = None,
    ) -> dict[str, UserData]:
        try:
            if not users_watched:
                users_watched: dict[str, UserData] = {}
            sync_library_names = {normalize_name(name) for name in sync_libraries}
            discovered_types = {
                normalize_name(name): kind for name, kind in (library_types or {}).items()
            }

            for user_name, user_id in users.items():
                user_key = normalize_name(user_name)
                if user_key not in users_watched:
                    users_watched[user_key] = UserData()

                all_libraries = self.query(f"/Users/{user_id}/Views", "get")
                if not all_libraries or not isinstance(all_libraries, dict):
                    logger.debug(
                        f"{self.server_type}: Failed to get all libraries for {user_name}"
                    )
                    continue

                for library in all_libraries.get("Items", []):
                    library_id = library.get("Id")
                    library_title = library.get("Name")
                    library_type = library.get("CollectionType") or discovered_types.get(
                        normalize_name(library_title) if library_title else ""
                    )

                    if not library_id or not library_title or not library_type:
                        logger.debug(
                            f"{self.server_type}: Failed to get library data for {user_name} {library_title}"
                        )
                        continue

                    if normalize_name(library_title) not in sync_library_names:
                        continue

                    if library_title in users_watched[user_key].libraries:
                        logger.info(
                            f"{self.server_type}: {user_name} {library_title} watched history has already been gathered, skipping"
                        )
                        continue

                    if library_type != "movies" and library_type != "tvshows":
                        continue

                    # Get watched for user
                    library_catalog = next(
                        (
                            data
                            for name, data in (catalogs or {}).items()
                            if normalize_name(name) == normalize_name(library_title)
                        ),
                        None,
                    )
                    if library_catalog is None:
                        library_data = self.get_user_library_watched(
                            user_name,
                            user_id,
                            "movies" if library_type == "movies" else "tvshows",
                            library_id,
                            library_title,
                        )
                    else:
                        library_data = self.get_user_library_watched_for_catalog(
                            user_name,
                            user_id,
                            "movies" if library_type == "movies" else "tvshows",
                            library_id,
                            library_title,
                            library_catalog,
                        )

                    if library_data is None:
                        continue

                    if user_key not in users_watched:
                        users_watched[user_key] = UserData()

                    users_watched[user_key].libraries[library_title] = (
                        library_data
                    )

            return users_watched
        except Exception as e:  # noqa: BLE001 - Keep SDK fetch failures isolated from other users and servers.
            logger.error(f"{self.server_type}: Failed to get watched, Error: {e}")
            return {}

    def update_user_watched(
        self,
        user_name: str,
        user_id: str,
        library_data: LibraryData,
        library_name: str,
        library_id: str,
        dryrun: bool,
    ) -> list[WatchedWriteOutcome]:
        outcomes: list[WatchedWriteOutcome] = []
        target_user = normalize_name(user_name)

        def optional_string(value: object) -> str | None:
            return str(value) if value is not None else None

        def add_outcome(
            status: WriteOutcomeStatus,
            media_item: MediaItem,
            *,
            completed: bool | None = None,
            target_identifiers: MediaIdentifiers | None = None,
            series_identifiers: MediaIdentifiers | None = None,
            target_item_id: object = None,
            reason: str | None = None,
        ) -> None:
            if status == "applied" and completed is not None:
                media_item = resulting_media_item(
                    media_item,
                    completed,
                    target_identifiers,
                )
            outcomes.append(
                WatchedWriteOutcome(
                    status=status,
                    target_user=target_user,
                    target_library=library_name,
                    media_item=media_item,
                    series_identifiers=series_identifiers,
                    target_user_id=user_id,
                    target_library_id=library_id,
                    target_item_id=optional_string(target_item_id),
                    reason=reason,
                )
            )

        def mark_watched(item_id: str | None, viewed_date: str) -> None:
            encoded_item_id = _encode_path_id(item_id, "item_id")
            encoded_user_id = _encode_path_id(user_id, "user_id")
            if self.server_type == "Jellyfin":
                date_played = urlencode({"datePlayed": viewed_date})
                self.query(
                    f"/Users/{encoded_user_id}/PlayedItems/{encoded_item_id}?{date_played}",
                    "post",
                )
                # PlayedItems records the play but carries no playback position;
                # position is written through UserData when the server supports
                # partial updates (update_partial). Confirm the play was actually
                # recorded so an "applied" outcome never describes a write the
                # server ignored. An explicit Played=false rejects the write;
                # an opaque shape without a Played field is not treated as
                # evidence either way.
                user_data = self.query(
                    f"/Users/{encoded_user_id}/Items/{encoded_item_id}/UserData",
                    "get",
                )
                if (
                    isinstance(user_data, dict)
                    and "Played" in user_data
                    and not user_data.get("Played")
                ):
                    raise RuntimeError(
                        f"Jellyfin did not record Played=true for item {item_id}"
                    )
                return

            self.query(
                f"/Users/{encoded_user_id}/Items/{encoded_item_id}/UserData",
                "post",
                json={
                    "PlayCount": 1,
                    "Played": True,
                    "PlaybackPositionTicks": 0,
                    "LastPlayedDate": viewed_date,
                },
            )

        def process_item(
            server_item: dict[str, Any],
            stored_item: MediaItem,
            identifiers: MediaIdentifiers,
            series_identifiers: MediaIdentifiers | None,
            target_item_id: str | None,
            item_name: str,
            *,
            log_unwatched: bool = False,
            log_show: str | None = None,
            log_episode: str | None = None,
        ) -> None:
            """Decide completed / unwatched / partial for one matched item and write it.

            Shared by the movie and episode branches so the write decision
            cannot drift between them. Writes are retried with exponential
            backoff; a failure is logged and reported as "failed" without
            aborting the rest of the batch.
            """
            viewed_date: str = stored_item.status.viewed_date.isoformat(
                timespec="milliseconds"
            ).replace("+00:00", "Z")
            current_data = server_item.get("UserData") or {}
            status = stored_item.status
            show_for_log = log_show if log_show is not None else item_name

            def finish(
                outcome_status: WriteOutcomeStatus,
                *,
                completed: bool | None = None,
                reason: str | None = None,
            ) -> None:
                add_outcome(
                    outcome_status,
                    stored_item,
                    completed=completed,
                    target_identifiers=identifiers,
                    series_identifiers=series_identifiers,
                    target_item_id=target_item_id,
                    reason=reason,
                )

            if status.completed:
                if current_data.get("Played") and not current_data.get(
                    "PlaybackPositionTicks", 0
                ):
                    finish("skipped", reason="already watched")
                    return
                msg = (
                    f"{self.server_type} [{self.server_settings.name}]: {item_name}"
                    f" as watched for {user_name} in {library_name}"
                )
                if not dryrun:
                    try:
                        self._write_with_retry(
                            lambda: mark_watched(target_item_id, viewed_date),
                            label=f"mark {item_name} watched",
                        )
                        record_pending_sync(
                            self.env,
                            stored_item,
                            self.server_settings.name,
                            MediaItem(identifiers=identifiers, status=status),
                        )
                    except Exception as error:  # noqa: BLE001
                        logger.error(
                            f"{self.server_type}: Failed to mark {item_name} as watched, Error: {error}"
                        )
                        finish("failed", completed=True, reason=str(error))
                        return
                logger.success(f"{'[DRYRUN] ' if dryrun else ''}{msg}")
                log_marked(
                    self.server_type,
                    self.server_name,
                    user_name,
                    library_name,
                    show_for_log,
                    episode=log_episode,
                    mark_file=self.app_settings.mark_file,
                )
                finish(
                    "skipped" if dryrun else "applied",
                    completed=True,
                    reason="dry-run" if dryrun else None,
                )
                return

            if status.manually_unwatched and status.manual_unwatched_at is not None:
                if (
                    not current_data.get("Played")
                    and current_data.get("PlaybackPositionTicks", 0) <= 100_000_000
                ):
                    finish("skipped", reason="already unwatched")
                    return
                msg = (
                    f"{self.server_type} [{self.server_settings.name}]: {item_name}"
                    f" as unwatched for {user_name} in {library_name}"
                )
                if not dryrun:
                    user_data_payload = {
                        "PlayCount": 0,
                        "Played": False,
                        "PlaybackPositionTicks": 0,
                        "LastPlayedDate": viewed_date,
                    }
                    try:
                        self._write_with_retry(
                            lambda: self.query(
                                f"/Users/{_encode_path_id(user_id, 'user_id')}/Items/"
                                f"{_encode_path_id(target_item_id, 'item_id')}/UserData",
                                "post",
                                json=user_data_payload,
                            ),
                            label=f"mark {item_name} unwatched",
                        )
                        record_pending_sync(
                            self.env,
                            stored_item,
                            self.server_settings.name,
                            MediaItem(identifiers=identifiers, status=status),
                        )
                    except Exception as error:  # noqa: BLE001
                        logger.error(
                            f"{self.server_type}: Failed to mark {item_name} as unwatched, Error: {error}"
                        )
                        finish("failed", completed=False, reason=str(error))
                        return
                logger.success(f"{'[DRYRUN] ' if dryrun else ''}{msg}")
                if log_unwatched:
                    log_marked(
                        self.server_type,
                        self.server_name,
                        user_name,
                        library_name,
                        show_for_log,
                        episode=log_episode,
                        mark_file=self.app_settings.mark_file,
                    )
                finish(
                    "skipped" if dryrun else "applied",
                    completed=False,
                    reason="dry-run" if dryrun else None,
                )
                return

            if self.update_partial:
                if (
                    not current_data.get("Played")
                    and abs(
                        current_data.get("PlaybackPositionTicks", 0) // 10_000
                        - status.time
                    )
                    <= 10_000
                ):
                    finish("skipped", reason="progress already matches")
                    return
                msg = (
                    f"{self.server_type} [{self.server_settings.name}]: {item_name}"
                    f" as partially watched for {floor(status.time / 60_000)} minutes"
                    f" for {user_name} in {library_name}"
                )
                if not dryrun:
                    user_data_payload = {
                        "PlayCount": 0,
                        "Played": False,
                        "PlaybackPositionTicks": status.time * 10_000,
                        "LastPlayedDate": viewed_date,
                    }
                    try:
                        self._write_with_retry(
                            lambda: self.query(
                                f"/Users/{_encode_path_id(user_id, 'user_id')}/Items/"
                                f"{_encode_path_id(target_item_id, 'item_id')}/UserData",
                                "post",
                                json=user_data_payload,
                            ),
                            label=f"update {item_name} timeline",
                        )
                        record_pending_sync(
                            self.env,
                            stored_item,
                            self.server_settings.name,
                            MediaItem(identifiers=identifiers, status=status),
                        )
                    except Exception as error:  # noqa: BLE001
                        logger.error(
                            f"{self.server_type}: Failed to update {item_name} timeline, Error: {error}"
                        )
                        finish("failed", completed=False, reason=str(error))
                        return
                logger.success(f"{'[DRYRUN] ' if dryrun else ''}{msg}")
                log_marked(
                    self.server_type,
                    self.server_name,
                    user_name,
                    library_name,
                    show_for_log,
                    episode=log_episode,
                    duration=floor(status.time / 60_000),
                    mark_file=self.app_settings.mark_file,
                )
                finish(
                    "skipped" if dryrun else "applied",
                    completed=False,
                    reason="dry-run" if dryrun else None,
                )
                return

            finish("unsupported", reason="partial updates are unsupported")

        # If there are no movies or shows to update, exit early.
        if not library_data.series and not library_data.movies:
            return outcomes

        logger.info(
            "{} [{}]: Updating watched for {} in library {}",
            self.server_type,
            self.server_settings.name,
            user_name,
            library_name,
        )

        # Update movies.
        if library_data.movies:
            try:
                jellyfin_search = self.query(
                    f"/Users/{user_id}/Items"
                    + f"?SortBy=SortName&SortOrder=Ascending&Recursive=True&ParentId={library_id}"
                    + "&Fields=ItemCounts,ProviderIds,Path,UserData&IncludeItemTypes=Movie&CollapseBoxSetItems=false",
                    "get",
                )
            except Exception as error:  # noqa: BLE001 - Keep SDK discovery and write failures local to this batch.
                logger.debug(
                    f"{self.server_type}: Failed to get movies for {user_name} {library_name}: {error}"
                )
                jellyfin_search = None

            matched_movies: set[int] = set()
            if not jellyfin_search or not isinstance(jellyfin_search, dict):
                for movie in library_data.movies:
                    add_outcome("uncertain", movie, reason="movie discovery failed")
            else:
                for jellyfin_video in jellyfin_search.get("Items", []):
                    jelly_identifiers = extract_identifiers_from_item(
                        self.server_type,
                        jellyfin_video,
                        self.app_settings.generate_guids,
                        self.app_settings.generate_locations,
                    )
                    # Check each stored movie for a match.
                    for movie_index, stored_movie in enumerate(library_data.movies):
                        if not check_same_identifiers(
                            jelly_identifiers, stored_movie.identifiers
                        ):
                            continue

                        matched_movies.add(movie_index)
                        target_item_id = jellyfin_video.get("Id")
                        item_name = jellyfin_video.get("Name")
                        process_item(
                            server_item=jellyfin_video,
                            stored_item=stored_movie,
                            identifiers=jelly_identifiers,
                            series_identifiers=None,
                            target_item_id=target_item_id,
                            item_name=item_name,
                        )
                        # A matched item's fate is decided (applied/skipped/
                        # failed/unsupported). Writes are retried and failures
                        # logged, but one failure never aborts the batch.
                        break

                for movie_index, stored_movie in enumerate(library_data.movies):
                    if movie_index not in matched_movies:
                        add_outcome("skipped", stored_movie, reason="media not found")

        # Update TV Shows (series/episodes).
        if library_data.series:
            try:
                jellyfin_search = self.query(
                    f"/Users/{user_id}/Items"
                    + f"?userId={user_id}&SortBy=SortName&SortOrder=Ascending&Recursive=True&ParentId={library_id}"
                    + "&Fields=ItemCounts,ProviderIds,Path&IncludeItemTypes=Series",
                    "get",
                )
            except Exception as error:  # noqa: BLE001 - Keep SDK discovery and write failures local to this batch.
                logger.debug(
                    f"{self.server_type}: Failed to get shows for {user_name} {library_name}: {error}"
                )
                jellyfin_search = None

            matched_episodes: set[tuple[int, int]] = set()
            if not jellyfin_search or not isinstance(jellyfin_search, dict):
                for series in library_data.series:
                    for episode in series.episodes:
                        add_outcome(
                            "uncertain",
                            episode,
                            series_identifiers=series.identifiers,
                            reason="show discovery failed",
                        )
            else:
                jellyfin_shows = [x for x in jellyfin_search.get("Items", [])]
                for jellyfin_show in jellyfin_shows:
                    jellyfin_show_identifiers = extract_identifiers_from_item(
                        self.server_type,
                        jellyfin_show,
                        self.app_settings.generate_guids,
                        self.app_settings.generate_locations,
                    )
                    # Try to find a matching series in the stored library.
                    for series_index, stored_series in enumerate(library_data.series):
                        if not check_same_identifiers(
                            jellyfin_show_identifiers, stored_series.identifiers
                        ):
                            continue

                        logger.trace(
                            f"Found matching show for '{jellyfin_show.get('Name')}'",
                        )
                        jellyfin_show_id = jellyfin_show.get("Id")
                        try:
                            if jellyfin_show_id is None:
                                raise ValueError("destination show has no ID")
                            jellyfin_episodes = self.query(
                                f"/Shows/{jellyfin_show_id}/Episodes"
                                + f"?userId={user_id}&Fields=ItemCounts,ProviderIds,Path,UserData",
                                "get",
                            )
                        except Exception as error:  # noqa: BLE001 - Keep SDK discovery and write failures local to this batch.
                            logger.debug(
                                f"{self.server_type}: Failed to get episodes for {user_name} {library_name} {jellyfin_show.get('Name')}: {error}"
                            )
                            jellyfin_episodes = None

                        if not jellyfin_episodes or not isinstance(
                            jellyfin_episodes, dict
                        ):
                            for episode_index, stored_ep in enumerate(
                                stored_series.episodes
                            ):
                                if (series_index, episode_index) not in matched_episodes:
                                    add_outcome(
                                        "uncertain",
                                        stored_ep,
                                        series_identifiers=stored_series.identifiers,
                                        reason="episode discovery failed",
                                    )
                            break

                        for jellyfin_episode in jellyfin_episodes.get("Items", []):
                            jellyfin_episode_identifiers = extract_identifiers_from_item(
                                self.server_type,
                                jellyfin_episode,
                                self.app_settings.generate_guids,
                                self.app_settings.generate_locations,
                            )
                            for episode_index, stored_ep in enumerate(
                                stored_series.episodes
                            ):
                                if not check_same_identifiers(
                                    jellyfin_episode_identifiers,
                                    stored_ep.identifiers,
                                ):
                                    continue

                                matched_episodes.add((series_index, episode_index))
                                target_item_id = jellyfin_episode.get("Id")
                                episode_name = (
                                    f"{jellyfin_episode.get('SeriesName')} "
                                    f"{jellyfin_episode.get('SeasonName')} Episode "
                                    f"{jellyfin_episode.get('IndexNumber')} "
                                    f"{jellyfin_episode.get('Name')}"
                                )
                                process_item(
                                    server_item=jellyfin_episode,
                                    stored_item=stored_ep,
                                    identifiers=jellyfin_episode_identifiers,
                                    series_identifiers=jellyfin_show_identifiers,
                                    target_item_id=target_item_id,
                                    item_name=episode_name,
                                    log_show=jellyfin_episode.get("SeriesName"),
                                    log_episode=jellyfin_episode.get("Name"),
                                )
                                # A matched episode's fate is decided; a failed
                                # write is retried and logged but never aborts
                                # the rest of the batch.
                                break
                        break

                for series_index, stored_series in enumerate(library_data.series):
                    for episode_index, stored_ep in enumerate(stored_series.episodes):
                        if (series_index, episode_index) not in matched_episodes:
                            logger.debug(
                                "{} [{}]: Could not match planned episode {} "
                                "from show {} in target library {}",
                                self.server_type,
                                self.server_settings.name,
                                stored_ep.identifiers,
                                stored_series.identifiers,
                                library_name,
                            )
                            add_outcome(
                                "skipped",
                                stored_ep,
                                series_identifiers=stored_series.identifiers,
                                reason="media not found",
                            )

        return outcomes

    def _resolve_local_users(
        self, source_server: str, source_user: str
    ) -> list[tuple[str, str]]:
        """
        Resolve a source-server username to every matching local user.

        Candidate names on this server come from the settings model
        (sync_targets_for_user — explicit user_mappings aliases plus the
        implicit same-username fallback). Every candidate matching one of this
        server's actual users is returned so one-to-many mappings reach every
        target account.
        """
        this_server = self.server_settings.name
        candidates = self.app_settings.sync_targets_for_user(
            source_server, source_user, this_server
        )
        candidates_normalized = {normalize_name(c) for c in candidates}
        matched: list[tuple[str, str]] = []

        for key, user_id in self.users.items():
            if normalize_name(key) in candidates_normalized:
                matched.append((key, user_id))

        return matched

    def _resolve_local_libraries(
        self,
        source_server: str,
        source_library: str,
        available_libraries: list[dict[str, Any]],
    ) -> list[tuple[str, str]]:
        """
        Resolve a source-server library name to every matching local library.

        Candidates come from sync_targets_for_library; every candidate present
        in `available_libraries` (matched on Name, case-insensitive) is
        returned, preserving the server's actual Name casing.
        """
        this_server = self.server_settings.name
        candidates = self.app_settings.sync_targets_for_library(
            source_server, source_library, this_server
        )
        candidates_normalized = {normalize_name(c) for c in candidates}
        matched: list[tuple[str, str]] = []

        for library in available_libraries:
            name = library.get("Name")
            lib_id = library.get("Id")
            if name and lib_id and normalize_name(name) in candidates_normalized:
                matched.append((name, lib_id))

        return matched

    def update_watched(
        self,
        watched_list: dict[str, UserData] | list[WatchedUpdate],
        source_server_name: str,
    ) -> list[WatchedWriteOutcome]:
        """
        Apply watch state from `watched_list` onto this server.

        User and library correspondence is resolved through the settings model
        via source_server's configured name, so explicit mappings and the
        implicit same-name fallback are both honored. A list of
        :class:`WatchedUpdate` values is scoped to one target user and library;
        a source-shaped dictionary is expanded to that form for compatibility.
        A write requires both the source user and source library to pass
        policy; the coarse server direction only admits the pair for
        processing.
        """
        dryrun = self.app_settings.dryrun
        write_outcomes: list[WatchedWriteOutcome] = []

        pending_updates = (
            watched_list
            if isinstance(watched_list, list)
            else expand_watched_updates(
                watched_list,
                source_server_name,
                self.server_settings.name,
                self.app_settings,
            )
        )

        for update in pending_updates:
            user = update.source_user
            if not self.app_settings.should_sync_user(
                user, source_server_name, self.server_settings.name
            ):
                logger.debug(
                    f"{self.server_type}: {user} (from {source_server_name}) skipped"
                )
                continue

            target_user_normalized = normalize_name(update.target_user)
            resolved_users = [
                resolved_user
                for resolved_user in self._resolve_local_users(
                    source_server_name, user
                )
                if normalize_name(resolved_user[0]) == target_user_normalized
            ]
            if not resolved_users:
                logger.info(
                    f"{self.server_type}: {user} (from {source_server_name}) not found on this server, skipping"
                )
                continue

            for user_name, user_id in resolved_users:
                jellyfin_libraries = self.query(
                    f"/Users/{user_id}/Views",
                    "get",
                )

                if not jellyfin_libraries or not isinstance(jellyfin_libraries, dict):
                    logger.debug(
                        f"{self.server_type}: Failed to get libraries for {user_name}"
                    )
                    continue

                available_libraries = [x for x in jellyfin_libraries.get("Items", [])]
                library_types = {
                    library.get("Id"): library.get("CollectionType")
                    for library in available_libraries
                }

                target_library_normalized = normalize_name(update.target_library)
                resolved_libraries = [
                    resolved_library
                    for resolved_library in self._resolve_local_libraries(
                        source_server_name,
                        update.source_library,
                        available_libraries,
                    )
                    if normalize_name(resolved_library[0]) == target_library_normalized
                ]
                if not resolved_libraries:
                    logger.info(
                        f"{self.server_type}: Library {update.source_library} (from {source_server_name}) not found in library list",
                    )
                    continue

                for resolved_library_name, library_id in resolved_libraries:
                    if not self.app_settings.should_sync_scope(
                        user,
                        update.source_library,
                        source_server_name,
                        self.server_settings.name,
                        library_type=update.library_data.library_type,
                        target_library_type=library_types.get(library_id),
                    ):
                        continue
                    try:
                        outcomes = self.update_user_watched(
                            user_name,
                            user_id,
                            update.library_data,
                            resolved_library_name,
                            library_id,
                            dryrun,
                        )
                        if outcomes:
                            write_outcomes.extend(outcomes)
                    except Exception as e:  # noqa: BLE001 - Keep an SDK failure isolated to this destination scope.
                        logger.error(
                            "{} [{}]: Error updating watched for {} in {}: {}",
                            self.server_type,
                            self.server_settings.name,
                            user_name,
                            resolved_library_name,
                            e,
                        )

        return write_outcomes
