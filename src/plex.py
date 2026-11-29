from __future__ import annotations

from datetime import UTC, datetime
from math import floor
from typing import Any

import requests
from loguru import logger
from plexapi.library import MovieSection, ShowSection
from plexapi.myplex import MyPlexAccount, MyPlexUser
from plexapi.server import PlexServer
from plexapi.video import Episode, Movie, Show
from requests.adapters import HTTPAdapter as RequestsHTTPAdapter
from urllib3.poolmanager import PoolManager

from src.functions import (
    filename_from_any_path,
    log_marked,
    normalize_name,
)
from src.progress import ProgressLogger
from src.settings import AppSettings, PlexSettings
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


def _error_reason(error: BaseException) -> str:
    """Return only the exception class name; adapter errors may contain credentials."""
    return type(error).__name__


# Bypass hostname validation for ssl. Taken from https://github.com/pkkid/python-plexapi/issues/143#issuecomment-775485186
class HostNameIgnoringAdapter(RequestsHTTPAdapter):
    def init_poolmanager(
        self, connections: int, maxsize: int | None, block=..., **pool_kwargs
    ) -> None:
        self.poolmanager = PoolManager(
            num_pools=connections,
            maxsize=maxsize,
            block=block,
            assert_hostname=False,
            **pool_kwargs,
        )


def extract_guids_from_item(
    item: Movie | Show | Episode, generate_guids: bool
) -> dict[str, str]:
    # If GENERATE_GUIDS is set to False, then return an empty dict
    if not generate_guids:
        return {}

    guids: dict[str, str] = dict(
        guid.id.split("://")
        for guid in item.guids
        if guid.id and len(guid.id.strip()) > 0
    )

    return guids


def extract_identifiers_from_item(
    item: Movie | Show | Episode,
    generate_guids: bool,
    generate_locations: bool,
) -> MediaIdentifiers:
    guids = extract_guids_from_item(item, generate_guids)
    locations = (
        tuple([filename_from_any_path(loc) for loc in item.locations])
        if generate_locations
        else ()
    )

    if generate_guids and not guids:
        location_text = (
            f", locations: {' '.join(item.locations)}"
            if generate_locations
            else ""
        )
        logger.debug(
            f"Plex: {item.title} has no guids{location_text}",
        )

    if generate_locations and not locations:
        logger.debug(
            f"Plex: {item.title} has no locations{f', guids: {guids}' if generate_guids else ''}",
        )

    return MediaIdentifiers(
        title=item.title,
        scope=(
            f"{item.grandparentTitle}|S{item.seasonNumber}"
            if isinstance(item, Episode)
            else None
        ),
        locations=locations,
        imdb_id=guids.get("imdb"),
        tvdb_id=guids.get("tvdb"),
        tmdb_id=guids.get("tmdb"),
    )


def get_mediaitem(
    item: Movie | Episode,
    completed: bool,
    generate_guids: bool = True,
    generate_locations: bool = True,
) -> MediaItem:
    last_viewed_at = item.lastViewedAt
    viewed_date = datetime.now(UTC)

    if last_viewed_at:
        # PlexAPI returns naive datetime in local system timezone
        # Get the local timezone and convert to UTC for consistent comparison
        local_tz = datetime.now().astimezone().tzinfo
        viewed_date = last_viewed_at.replace(tzinfo=local_tz).astimezone(UTC)

    # Plex does not remove completion status if a user has watched it before but then rewatches but does not finish.
    # So if the item is marked as complete but the view status is not less than 60 seconds, we will consider it as not completed.
    # Viewoffset gets set to 0 when a video is marked as watched
    actually_completed = completed and item.viewOffset < 60_000

    return MediaItem(
        identifiers=extract_identifiers_from_item(
            item, generate_guids, generate_locations
        ),
        status=WatchedStatus(
            completed=actually_completed, time=item.viewOffset, viewed_date=viewed_date
        ),
    )


def _search_library_items(
    section: Any,
    settings: AppSettings,
) -> list[Any]:
    """Fetch every item from one Plex library section.

    With ``plex_library_page_size`` unset this performs one unbounded
    ``section.search()`` call (the pre-existing behavior: every item is loaded so
    complete -> partial transitions and catalogs are never silently truncated).
    When set, results are walked page-by-page via ``container_start``/``container_size``
    and an optional ``plex_library_max_items`` cap truncates the result with a log
    warning so runaway libraries cannot consume unbounded memory.
    """
    page_size = settings.plex_library_page_size
    max_items = settings.plex_library_max_items
    if page_size is None and max_items is None:
        return section.search()
    page_size = page_size or 1000

    collected: list[Any] = []
    start = 0
    while True:
        page = section.search(container_start=start, container_size=page_size)
        if not page:
            break
        collected.extend(page)
        if max_items is not None and len(collected) >= max_items:
            logger.warning(
                "Plex: library scan truncated at %d items by plex_library_max_items; "
                "results beyond the cap were not examined.",
                max_items,
            )
            break
        if len(page) < page_size:
            break
        start += page_size
    return collected[:max_items] if max_items is not None else collected


# class plex accept base url and token and username and password but default with none
class Plex:
    @property
    def env(self) -> dict:
        return STATE_ENV

    def __init__(
        self,
        app_settings: AppSettings,
        server_settings: PlexSettings,
        session: requests.Session | None = None,
    ) -> None:
        self.app_settings: AppSettings = app_settings
        self.server_settings = server_settings

        self.server_type: str = "Plex"
        if server_settings.ssl_bypass:
            # Session for ssl bypass
            session = requests.Session()
            # By pass ssl hostname check https://github.com/pkkid/python-plexapi/issues/143#issuecomment-775485186
            session.mount("https://", HostNameIgnoringAdapter())
        self.session = session

        if server_settings.token:
            self.plex: PlexServer = self.login(
                server_settings.baseurl,
                server_settings.token.get_secret_value(),
                None,
                None,
                None,
            )
        elif server_settings.password:
            self.plex: PlexServer = self.login(
                server_settings.baseurl,
                None,
                server_settings.username,
                server_settings.password.get_secret_value(),
                server_settings.servername,
            )
        else:
            raise ValueError(
                f"Plex server '{server_settings.name}' needs either a 'token' or "
                "the 'username'/'password'/'servername' triple."
            )

        # plexapi exposes the effective base URL only through the private
        # ``_baseurl`` attribute. settings.baseurl may be None on account
        # discovery logins (resource.connect() resolves it), so cache what
        # plexapi resolved here rather than trusting the configured field.
        self.base_url: str = self.plex._baseurl

        if server_settings.account_token:
            self.admin_user: MyPlexAccount = MyPlexAccount(
                token=server_settings.account_token.get_secret_value()
            )
        else:
            self.admin_user = self.plex.myPlexAccount()
        self.users: list[MyPlexUser | MyPlexAccount] = self.get_users()

    def login(
        self,
        base_url: str | None,
        token: str | None,
        user_name: str | None,
        password: str | None,
        server_name: str | None,
    ) -> PlexServer:
        try:
            if base_url and token:
                plex: PlexServer = PlexServer(base_url, token, session=self.session)
            elif user_name and password and server_name:
                # Login via plex account
                account = MyPlexAccount(user_name, password)
                plex = account.resource(server_name).connect()
            else:
                raise ValueError("No complete plex credentials provided")

            return plex
        except Exception as e:
            if user_name:
                msg = f"Failed to login via plex account {user_name}"
                logger.error(f"Plex: Failed to login, {msg}, Error: {_error_reason(e)}")
            else:
                logger.error(f"Plex: Failed to login, Error: {_error_reason(e)}")
            raise

    def info(self) -> str:
        return f"Plex {self.plex.friendlyName}: {self.plex.version}"

    def get_users(self) -> list[MyPlexUser | MyPlexAccount]:
        try:
            users: list[MyPlexUser | MyPlexAccount] = self.admin_user.users()

            # append self to users
            users.append(self.admin_user)

            return users
        except Exception as e:
            logger.error(f"Plex: Failed to get users, Error: {_error_reason(e)}")
            raise

    def get_libraries(self) -> dict[str, str]:
        try:
            output = {}

            libraries = self.plex.library.sections()
            logger.debug(
                f"Plex: All Libraries {[library.title for library in libraries]}"
            )

            for library in libraries:
                library_title = library.title
                library_type = library.type

                if library_type not in ["movie", "show"]:
                    logger.debug(
                        f"Plex: Skipping Library {library_title} found type {library_type}",
                    )
                    continue

                output[library_title] = library_type

            return output
        except Exception as e:
            logger.error(f"Plex: Failed to get libraries, Error: {_error_reason(e)}")
            raise

    def get_user_libraries(
        self, user: MyPlexUser | MyPlexAccount,
    ) -> dict[str, str]:
        """Return supported sections using this user's server access."""
        if user == self.admin_user:
            user_plex = self.plex
        elif isinstance(user, MyPlexUser):
            token = user.get_token(self.plex.machineIdentifier)
            if not token:
                return {}
            user_plex = self.login(self.base_url, token, None, None, None)
        else:
            return {}
        return {
            library.title: library.type
            for library in user_plex.library.sections()
            if library.type in {"movie", "show"}
        }

    def get_user_library_sizes(
        self, user: MyPlexUser | MyPlexAccount
    ) -> dict[str, int]:
        if user == self.admin_user:
            user_plex = self.plex
        elif isinstance(user, MyPlexUser):
            token = user.get_token(self.plex.machineIdentifier)
            if not token:
                return {}
            user_plex = self.login(self.base_url, token, None, None, None)
        else:
            return {}

        sizes = {}
        for library in user_plex.library.sections():
            size = library.totalViewSize(includeCollections=False)
            if isinstance(size, int) and size >= 0:
                sizes[library.title] = size
        return sizes

    def get_user_library_watched(
        self, user_name: str, user_plex: PlexServer, library: MovieSection | ShowSection
    ) -> LibraryData | None:
        try:
            logger.info(
                "Plex [{}]: Generating watched for {} in library {}",
                self.server_settings.name,
                user_name,
                library.title,
            )
            watched = LibraryData(title=library.title)

            library_videos = user_plex.library.section(library.title)

            if library.type == "movie":
                videos = _search_library_items(library_videos, self.app_settings)
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Building watched list for {library.title} movies",
                    len(videos),
                )
                progress.update(0)
                for index, video in enumerate(videos, start=1):
                    video_item = get_mediaitem(
                        video,
                        video.isWatched,
                        self.app_settings.generate_guids,
                        self.app_settings.generate_locations,
                    )
                    logger.trace(
                        f"Plex: {video.title} isWatched={video.isWatched} "
                        f"viewOffset={video.viewOffset}"
                    )
                    if (
                        video.isWatched
                        or video.viewOffset >= WATCHED_TIME_THRESHOLD_MS
                        or was_previously_watched(
                            video_item, self.env, self.server_settings.name
                        )
                    ):
                        watched.movies.append(video_item)
                    progress.update(index)

            elif library.type == "show":
                # Keep track of processed shows to reduce duplicate shows
                shows = []
                processed_show_keys = set()
                for show in _search_library_items(library_videos, self.app_settings):
                    if show.key in processed_show_keys:
                        continue
                    processed_show_keys.add(show.key)
                    shows.append(show)
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Building watched list for {library.title} shows",
                    len(shows),
                )
                progress.update(0)
                for index, show in enumerate(shows, start=1):
                    show_guids = extract_guids_from_item(
                        show, self.app_settings.generate_guids
                    )
                    episode_mediaitem = []

                    # Fetch watched or partially watched episodes
                    for episode in show.episodes():
                        episode_item = get_mediaitem(
                            episode,
                            episode.isWatched,
                            self.app_settings.generate_guids,
                            self.app_settings.generate_locations,
                        )
                        logger.trace(
                            f"Plex: {show.title} {episode.title} "
                            f"isWatched={episode.isWatched} viewOffset={episode.viewOffset}"
                        )
                        if (
                            episode.isWatched
                            or episode.viewOffset >= WATCHED_TIME_THRESHOLD_MS
                            or was_previously_watched(
                                episode_item, self.env, self.server_settings.name
                            )
                        ):
                            episode_mediaitem.append(episode_item)

                    if episode_mediaitem:
                        watched.series.append(
                            Series(
                                identifiers=MediaIdentifiers(
                                    title=show.title,
                                    locations=(
                                        tuple(
                                            [
                                                filename_from_any_path(location)
                                                for location in show.locations
                                            ]
                                        )
                                        if self.app_settings.generate_locations
                                        else ()
                                    ),
                                    imdb_id=show_guids.get("imdb"),
                                    tvdb_id=show_guids.get("tvdb"),
                                    tmdb_id=show_guids.get("tmdb"),
                                ),
                                episodes=episode_mediaitem,
                            )
                        )
                    progress.update(index)

            return watched

        except Exception as e:  # noqa: BLE001
            logger.error(
                "Plex [{}]: Failed to get watched for {} in library {}: {}",
                self.server_settings.name,
                user_name,
                library.title,
                e,
            )
            return None

    def get_user_library_catalog(
        self,
        user_name: str,
        user: MyPlexUser | MyPlexAccount,
        library_name: str,
    ) -> LibraryData | None:
        try:
            if user == self.admin_user:
                user_plex = self.plex
            elif isinstance(user, MyPlexUser):
                token = user.get_token(self.plex.machineIdentifier)
                if not token:
                    return None
                user_plex = self.login(self.base_url, token, None, None, None)
            else:
                return None

            library = user_plex.library.section(library_name)
            catalog = LibraryData(title=library_name)
            if library.type == "movie":
                movies = _search_library_items(library, self.app_settings)
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Building media catalog for {library_name} movies",
                    len(movies),
                )
                progress.update(0)
                for index, movie in enumerate(movies, start=1):
                    catalog.movies.append(
                        get_mediaitem(
                            movie,
                            movie.isWatched,
                            self.app_settings.generate_guids,
                            self.app_settings.generate_locations,
                        )
                    )
                    progress.update(index)
            elif library.type == "show":
                shows = _search_library_items(library, self.app_settings)
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Building media catalog for {library_name} shows",
                    len(shows),
                )
                progress.update(0)
                for index, show in enumerate(shows, start=1):
                    episodes = [
                        get_mediaitem(
                            episode,
                            episode.isWatched,
                            self.app_settings.generate_guids,
                            self.app_settings.generate_locations,
                        )
                        for episode in show.episodes()
                    ]
                    catalog.series.append(
                        Series(
                            identifiers=extract_identifiers_from_item(
                                show,
                                self.app_settings.generate_guids,
                                self.app_settings.generate_locations,
                            ),
                            episodes=episodes,
                        )
                    )
                    progress.update(index)
            else:
                return None
            logger.info(
                "Plex [{}]: Built catalog of {} items from {} for {}",
                self.server_settings.name,
                len(catalog.movies)
                if library.type == "movie"
                else sum(len(show.episodes) for show in catalog.series),
                library_name,
                user_name,
            )
            return catalog
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Plex [{}]: Failed to build catalog for {} in library {} ({})",
                self.server_settings.name,
                user_name,
                library_name,
                type(error).__name__,
            )
            return None

    def get_user_library_watched_for_catalog(
        self,
        user_name: str,
        user_plex: PlexServer,
        library: MovieSection | ShowSection,
        catalog: LibraryData,
    ) -> LibraryData | None:
        """Read only media matching a catalog, avoiding a full library walk."""
        try:
            logger.info(
                "Plex [{}]: Generating catalog-scoped watched state for {} "
                "in library {}",
                self.server_settings.name,
                user_name,
                library.title,
            )
            section = user_plex.library.section(library.title)
            watched = LibraryData(title=library.title)

            def search_matches(identifiers: MediaIdentifiers, media_type: str):
                candidates = []
                for provider, value in (
                    ("imdb", identifiers.imdb_id),
                    ("tmdb", identifiers.tmdb_id),
                    ("tvdb", identifiers.tvdb_id),
                ):
                    if not value:
                        continue
                    candidates.extend(
                        section.search(
                            guid=f"{provider}://{value}", libtype=media_type
                        )
                    )
                if identifiers.title:
                    candidates.extend(
                        section.search(title=identifiers.title, libtype=media_type)
                    )

                matched = []
                seen = set()
                for candidate in candidates:
                    key = getattr(candidate, "ratingKey", None) or candidate.key
                    if key in seen:
                        continue
                    seen.add(key)
                    if check_same_identifiers(
                        identifiers,
                        extract_identifiers_from_item(
                            candidate,
                            self.app_settings.generate_guids,
                            self.app_settings.generate_locations,
                        ),
                    ):
                        matched.append(candidate)
                return matched

            if library.type == "movie":
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Matching catalog movies in {library.title}",
                    len(catalog.movies),
                )
                progress.update(0)
                for index, expected in enumerate(catalog.movies, start=1):
                    for movie in search_matches(expected.identifiers, "movie"):
                        item = get_mediaitem(
                            movie,
                            movie.isWatched,
                            self.app_settings.generate_guids,
                            self.app_settings.generate_locations,
                        )
                        if not (
                            item.status.completed
                            or item.status.time >= WATCHED_TIME_THRESHOLD_MS
                            or was_previously_watched(
                                item, self.env, self.server_settings.name
                            )
                        ):
                            item = item.model_copy(
                                update={
                                    "status": item.status.model_copy(
                                        update={"completed": False, "time": 0}
                                    )
                                }
                            )
                        watched.movies.append(item)
                    progress.update(index)

            elif library.type == "show":
                progress = ProgressLogger(
                    self.server_settings.name,
                    f"Matching catalog shows in {library.title}",
                    len(catalog.series),
                )
                progress.update(0)
                for index, expected_show in enumerate(catalog.series, start=1):
                    logger.debug(
                        "Plex [{}]: Matching catalog show {}/{}: {}",
                        self.server_settings.name,
                        index,
                        len(catalog.series),
                        expected_show.identifiers.title,
                    )
                    matched_shows = search_matches(
                        expected_show.identifiers, "show"
                    )
                    expected_episodes = expected_show.episodes
                    matched_episode_count = 0
                    watched_episode_count = 0
                    for show in matched_shows:
                        show_guids = extract_guids_from_item(
                            show, self.app_settings.generate_guids
                        )
                        episode_mediaitems = []
                        for episode in show.episodes():
                            episode_identifiers = extract_identifiers_from_item(
                                episode,
                                self.app_settings.generate_guids,
                                self.app_settings.generate_locations,
                            )
                            if not any(
                                check_same_identifiers(
                                    expected.identifiers, episode_identifiers
                                )
                                for expected in expected_episodes
                            ):
                                continue
                            matched_episode_count += 1
                            item = get_mediaitem(
                                episode,
                                episode.isWatched,
                                self.app_settings.generate_guids,
                                self.app_settings.generate_locations,
                            )
                            if item.status.completed or item.status.time >= 60_000:
                                watched_episode_count += 1
                            if not (
                                item.status.completed
                                or item.status.time >= WATCHED_TIME_THRESHOLD_MS
                                or was_previously_watched(
                                    item, self.env, self.server_settings.name
                                )
                            ):
                                item = item.model_copy(
                                    update={
                                        "status": item.status.model_copy(
                                            update={"completed": False, "time": 0}
                                        )
                                    }
                                )
                            episode_mediaitems.append(item)

                        if episode_mediaitems:
                            watched.series.append(
                                Series(
                                    identifiers=MediaIdentifiers(
                                        title=show.title,
                                        locations=(
                                            tuple(
                                                filename_from_any_path(location)
                                                for location in show.locations
                                            )
                                            if self.app_settings.generate_locations
                                            else ()
                                        ),
                                        imdb_id=show_guids.get("imdb"),
                                        tvdb_id=show_guids.get("tvdb"),
                                        tmdb_id=show_guids.get("tmdb"),
                                    ),
                                    episodes=episode_mediaitems,
                                )
                            )
                    logger.debug(
                        "Plex [{}]: Catalog show {} matched {} Plex shows and "
                        "{}/{} episodes ({} watched or partially watched)",
                        self.server_settings.name,
                        expected_show.identifiers.title,
                        len(matched_shows),
                        matched_episode_count,
                        len(expected_episodes),
                        watched_episode_count,
                    )
                    progress.update(index)

            return watched
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Plex [{}]: Failed catalog-scoped watched fetch for {} in "
                "library {} ({})",
                self.server_settings.name,
                user_name,
                library.title,
                type(error).__name__,
            )
            return None

    def get_watched(
        self,
        users: list[MyPlexUser | MyPlexAccount],
        sync_libraries: list[str],
        users_watched: dict[str, UserData] | None = None,
        *,
        catalogs: dict[str, LibraryData] | None = None,
    ) -> dict[str, UserData]:
        try:
            if not users_watched:
                users_watched: dict[str, UserData] = {}
            sync_library_names = {normalize_name(name) for name in sync_libraries}

            for user in users:
                if self.admin_user == user:
                    user_plex = self.plex
                elif isinstance(user, MyPlexUser):
                    token = user.get_token(self.plex.machineIdentifier)
                    if token:
                        user_plex = self.login(self.base_url, token, None, None, None)
                    else:
                        logger.error(
                            f"Plex: Failed to get token for {user.title}, skipping",
                        )
                        continue
                else:
                    logger.warning("Plex: Skipping non-admin account {}", user.title)
                    continue

                user_name = normalize_name(user.username if user.username else user.title)

                libraries = user_plex.library.sections()

                for library in libraries:
                    if normalize_name(library.title) not in sync_library_names:
                        continue

                    if user_name not in users_watched:
                        users_watched[user_name] = UserData()

                    if library.title in users_watched[user_name].libraries:
                        logger.info(
                            f"Plex: {user_name} {library.title} watched history has already been gathered, skipping"
                        )
                        continue

                    catalog = next(
                        (
                            data
                            for name, data in (catalogs or {}).items()
                            if normalize_name(name) == normalize_name(library.title)
                        ),
                        None,
                    )
                    if catalog is None:
                        library_data = self.get_user_library_watched(
                            user_name, user_plex, library
                        )
                    else:
                        library_data = self.get_user_library_watched_for_catalog(
                            user_name, user_plex, library, catalog
                        )

                    if library_data is None:
                        continue

                    users_watched[user_name].libraries[library.title] = library_data

            return users_watched
        except Exception as e:  # noqa: BLE001
            logger.error(f"Plex: Failed to get users watched, Error: {_error_reason(e)}")
            return {}

    def update_user_watched(
        self,
        user: MyPlexAccount | MyPlexUser,
        plex_server: PlexServer,
        library_data: LibraryData,
        library_name: str,
        dryrun: bool,
    ) -> list[WatchedWriteOutcome]:
        outcomes: list[WatchedWriteOutcome] = []
        target_user = normalize_name(user.username if user.username else user.title)
        target_user_id = getattr(user, "id", None)
        target_user_id = (
            str(target_user_id) if target_user_id is not None else None
        )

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
                    target_user_id=target_user_id,
                    target_item_id=optional_string(target_item_id),
                    reason=reason,
                )
            )

        # If there are no movies or shows to update, exit early.
        if not library_data.series and not library_data.movies:
            return outcomes

        logger.info(
            "Plex [{}]: Updating watched for {} in library {}",
            self.server_settings.name,
            user.title,
            library_name,
        )
        library_section = plex_server.library.section(library_name)
        if not library_section:
            logger.error(
                f"Plex: Library {library_name} not found for {user.title}, skipping",
            )
            for movie in library_data.movies:
                add_outcome("uncertain", movie, reason="destination library missing")
            for series in library_data.series:
                for episode in series.episodes:
                    add_outcome(
                        "uncertain",
                        episode,
                        series_identifiers=series.identifiers,
                        reason="destination library missing",
                    )
            return outcomes

        # Update movies.
        if library_data.movies:
            # Search for Plex movies that are currently marked as unwatched.
            try:
                plex_movies = _search_library_items(library_section, self.app_settings)
            except Exception as error:  # noqa: BLE001
                logger.error(
                    f"Plex: Failed to find movies for {user.title} in {library_name}, Error: {_error_reason(error)}"
                )
                for movie in library_data.movies:
                    add_outcome("uncertain", movie, reason="movie discovery failed")
                plex_movies = []

            matched_movies: set[int] = set()
            for plex_movie in plex_movies:
                plex_identifiers = extract_identifiers_from_item(
                    plex_movie,
                    self.app_settings.generate_guids,
                    self.app_settings.generate_locations,
                )
                # Check each stored movie for a match.
                for movie_index, stored_movie in enumerate(library_data.movies):
                    if check_same_identifiers(
                        plex_identifiers, stored_movie.identifiers
                    ):
                        matched_movies.add(movie_index)
                        target_item_id = getattr(plex_movie, "ratingKey", None)
                        # If the stored movie is marked as watched (or has enough progress),
                        # update the Plex movie accordingly.
                        if stored_movie.status.completed:
                            if plex_movie.isWatched and plex_movie.viewOffset < 60_000:
                                add_outcome(
                                    "skipped",
                                    stored_movie,
                                    target_identifiers=plex_identifiers,
                                    target_item_id=target_item_id,
                                    reason="already watched",
                                )
                                break
                            msg = f"Plex [{self.server_settings.name}]: {plex_movie.title} as watched for {user.title} in {library_name}"
                            if not dryrun:
                                try:
                                    plex_movie.markWatched()
                                    record_pending_sync(
                                        self.env,
                                        stored_movie,
                                        self.server_settings.name,
                                        MediaItem(
                                            identifiers=plex_identifiers,
                                            status=stored_movie.status,
                                        ),
                                    )
                                except Exception as e:  # noqa: BLE001
                                    logger.error(
                                        f"Plex: Failed to mark {plex_movie.title} as watched, Error: {_error_reason(e)}"
                                    )
                                    add_outcome(
                                        "failed",
                                        stored_movie,
                                        completed=True,
                                        target_item_id=target_item_id,
                                        reason=_error_reason(e),
                                    )
                                    continue

                            logger.success(f"{'[DRYRUN] ' if dryrun else ''}{msg}")
                            log_marked(
                                "Plex",
                                plex_server.friendlyName,
                                user.title,
                                library_name,
                                plex_movie.title,
                                None,
                                None,
                                mark_file=self.app_settings.mark_file,
                            )
                            add_outcome(
                                "skipped" if dryrun else "applied",
                                stored_movie,
                                completed=True,
                                target_identifiers=plex_identifiers,
                                target_item_id=target_item_id,
                                reason="dry-run" if dryrun else None,
                            )
                        elif (
                            stored_movie.status.manually_unwatched
                            and stored_movie.status.manual_unwatched_at is not None
                        ):
                            if (
                                not plex_movie.isWatched
                                and plex_movie.viewOffset <= 10_000
                            ):
                                add_outcome(
                                    "skipped",
                                    stored_movie,
                                    target_identifiers=plex_identifiers,
                                    target_item_id=target_item_id,
                                    reason="already unwatched",
                                )
                                break
                            msg = f"Plex [{self.server_settings.name}]: {plex_movie.title} as unwatched for {user.title} in {library_name}"
                            if not dryrun:
                                try:
                                    plex_movie.markUnwatched()
                                    plex_movie.updateTimeline(0)
                                    record_pending_sync(
                                        self.env,
                                        stored_movie,
                                        self.server_settings.name,
                                        MediaItem(
                                            identifiers=plex_identifiers,
                                            status=stored_movie.status,
                                        ),
                                    )
                                except Exception as e:  # noqa: BLE001
                                    logger.error(
                                        f"Plex: Failed to mark {plex_movie.title} as unwatched, Error: {_error_reason(e)}"
                                    )
                                    add_outcome(
                                        "failed",
                                        stored_movie,
                                        completed=False,
                                        target_item_id=target_item_id,
                                        reason=_error_reason(e),
                                    )
                                    continue

                            logger.success(f"{'[DRYRUN] ' if dryrun else ''}{msg}")
                            add_outcome(
                                "skipped" if dryrun else "applied",
                                stored_movie,
                                completed=False,
                                target_identifiers=plex_identifiers,
                                target_item_id=target_item_id,
                                reason="dry-run" if dryrun else None,
                            )
                        else:
                            if (
                                not plex_movie.isWatched
                                and abs(
                                    plex_movie.viewOffset - stored_movie.status.time
                                )
                                <= 10_000
                            ):
                                add_outcome(
                                    "skipped",
                                    stored_movie,
                                    target_identifiers=plex_identifiers,
                                    target_item_id=target_item_id,
                                    reason="progress already matches",
                                )
                                break
                            msg = f"Plex [{self.server_settings.name}]: {plex_movie.title} as partially watched for {floor(stored_movie.status.time / 60_000)} minutes for {user.title} in {library_name}"
                            if not dryrun:
                                try:
                                    plex_movie.markUnwatched()  # Unmark as watched first so completed status is set to false
                                    plex_movie.updateTimeline(stored_movie.status.time)
                                    record_pending_sync(
                                        self.env,
                                        stored_movie,
                                        self.server_settings.name,
                                        MediaItem(
                                            identifiers=plex_identifiers,
                                            status=stored_movie.status,
                                        ),
                                    )
                                except Exception as e:  # noqa: BLE001
                                    logger.error(
                                        f"Plex: Failed to update {plex_movie.title} timeline, Error: {_error_reason(e)}"
                                    )
                                    add_outcome(
                                        "failed",
                                        stored_movie,
                                        completed=False,
                                        target_item_id=target_item_id,
                                        reason=_error_reason(e),
                                    )
                                    continue

                            logger.success(f"{'[DRYRUN] ' if dryrun else ''}{msg}")
                            log_marked(
                                "Plex",
                                plex_server.friendlyName,
                                user.title,
                                library_name,
                                plex_movie.title,
                                duration=stored_movie.status.time,
                                mark_file=self.app_settings.mark_file,
                            )
                            add_outcome(
                                "skipped" if dryrun else "applied",
                                stored_movie,
                                completed=False,
                                target_identifiers=plex_identifiers,
                                target_item_id=target_item_id,
                                reason="dry-run" if dryrun else None,
                            )
                        # Once matched, no need to check further.
                        break

            for movie_index, stored_movie in enumerate(library_data.movies):
                if movie_index not in matched_movies:
                    add_outcome("skipped", stored_movie, reason="media not found")

        # Update TV Shows (series/episodes).
        if library_data.series:
            # For each Plex show in the library section:
            try:
                plex_shows = _search_library_items(library_section, self.app_settings)
            except Exception as error:  # noqa: BLE001
                logger.error(
                    f"Plex: Failed to find shows for {user.title} in {library_name}, Error: {_error_reason(error)}"
                )
                for series in library_data.series:
                    for episode in series.episodes:
                        add_outcome(
                            "uncertain",
                            episode,
                            series_identifiers=series.identifiers,
                            reason="show discovery failed",
                        )
                plex_shows = []

            matched_episodes: set[tuple[int, int]] = set()
            for plex_show in plex_shows:
                # Extract identifiers from the Plex show.
                plex_show_identifiers = extract_identifiers_from_item(
                    plex_show,
                    self.app_settings.generate_guids,
                    self.app_settings.generate_locations,
                )
                # Try to find a matching series in your stored library.
                for series_index, stored_series in enumerate(library_data.series):
                    if check_same_identifiers(
                        plex_show_identifiers, stored_series.identifiers
                    ):
                        logger.trace(f"Found matching show for '{plex_show.title}'")
                        # Now update episodes.
                        # Get the list of Plex episodes for this show.
                        try:
                            plex_episodes = plex_show.episodes()
                        except Exception as error:  # noqa: BLE001
                            logger.error(
                                f"Plex: Failed to find episodes for {user.title} in {library_name} {plex_show.title}, Error: {_error_reason(error)}"
                            )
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

                        for plex_episode in plex_episodes:
                            plex_episode_identifiers = extract_identifiers_from_item(
                                plex_episode,
                                self.app_settings.generate_guids,
                                self.app_settings.generate_locations,
                            )
                            for episode_index, stored_ep in enumerate(
                                stored_series.episodes
                            ):
                                if check_same_identifiers(
                                    plex_episode_identifiers, stored_ep.identifiers
                                ):
                                    matched_episodes.add((series_index, episode_index))
                                    target_item_id = getattr(
                                        plex_episode, "ratingKey", None
                                    )
                                    if stored_ep.status.completed:
                                        if (
                                            plex_episode.isWatched
                                            and plex_episode.viewOffset < 60_000
                                        ):
                                            add_outcome(
                                                "skipped",
                                                stored_ep,
                                                target_identifiers=plex_episode_identifiers,
                                                series_identifiers=plex_show_identifiers,
                                                target_item_id=target_item_id,
                                                reason="already watched",
                                            )
                                            break
                                        msg = f"Plex [{self.server_settings.name}]: {plex_show.title} {plex_episode.title} as watched for {user.title} in {library_name}"
                                        if not dryrun:
                                            try:
                                                plex_episode.markWatched()
                                                record_pending_sync(
                                                    self.env,
                                                    stored_ep,
                                                    self.server_settings.name,
                                                    MediaItem(
                                                        identifiers=plex_episode_identifiers,
                                                        status=stored_ep.status,
                                                    ),
                                                )
                                            except Exception as e:  # noqa: BLE001
                                                logger.error(
                                                    f"Plex: Failed to mark {plex_show.title} {plex_episode.title} as watched, Error: {_error_reason(e)}"
                                                )
                                                add_outcome(
                                                    "failed",
                                                    stored_ep,
                                                    completed=True,
                                                    series_identifiers=stored_series.identifiers,
                                                    target_item_id=target_item_id,
                                                    reason=_error_reason(e),
                                                )
                                                continue

                                        logger.success(
                                            f"{'[DRYRUN] ' if dryrun else ''}{msg}"
                                        )
                                        log_marked(
                                            "Plex",
                                            plex_server.friendlyName,
                                            user.title,
                                            library_name,
                                            plex_show.title,
                                            plex_episode.title,
                                            mark_file=self.app_settings.mark_file,
                                        )
                                        add_outcome(
                                            "skipped" if dryrun else "applied",
                                            stored_ep,
                                            completed=True,
                                            target_identifiers=plex_episode_identifiers,
                                            series_identifiers=plex_show_identifiers,
                                            target_item_id=target_item_id,
                                            reason="dry-run" if dryrun else None,
                                        )
                                    elif (
                                        stored_ep.status.manually_unwatched
                                        and stored_ep.status.manual_unwatched_at
                                        is not None
                                    ):
                                        if (
                                            not plex_episode.isWatched
                                            and plex_episode.viewOffset <= 10_000
                                        ):
                                            add_outcome(
                                                "skipped",
                                                stored_ep,
                                                target_identifiers=plex_episode_identifiers,
                                                series_identifiers=plex_show_identifiers,
                                                target_item_id=target_item_id,
                                                reason="already unwatched",
                                            )
                                            break
                                        msg = f"Plex [{self.server_settings.name}]: {plex_show.title} {plex_episode.title} as unwatched for {user.title} in {library_name}"
                                        if not dryrun:
                                            try:
                                                plex_episode.markUnwatched()
                                                plex_episode.updateTimeline(0)
                                                record_pending_sync(
                                                    self.env,
                                                    stored_ep,
                                                    self.server_settings.name,
                                                    MediaItem(
                                                        identifiers=plex_episode_identifiers,
                                                        status=stored_ep.status,
                                                    ),
                                                )
                                            except Exception as e:  # noqa: BLE001
                                                logger.error(
                                                    f"Plex: Failed to mark {plex_show.title} {plex_episode.title} as unwatched, Error: {_error_reason(e)}"
                                                )
                                                add_outcome(
                                                    "failed",
                                                    stored_ep,
                                                    completed=False,
                                                    series_identifiers=stored_series.identifiers,
                                                    target_item_id=target_item_id,
                                                    reason=_error_reason(e),
                                                )
                                                continue

                                        logger.success(
                                            f"{'[DRYRUN] ' if dryrun else ''}{msg}"
                                        )
                                        add_outcome(
                                            "skipped" if dryrun else "applied",
                                            stored_ep,
                                            completed=False,
                                            target_identifiers=plex_episode_identifiers,
                                            series_identifiers=plex_show_identifiers,
                                            target_item_id=target_item_id,
                                            reason="dry-run" if dryrun else None,
                                        )
                                    else:
                                        if (
                                            not plex_episode.isWatched
                                            and abs(
                                                plex_episode.viewOffset
                                                - stored_ep.status.time
                                            )
                                            <= 10_000
                                        ):
                                            add_outcome(
                                                "skipped",
                                                stored_ep,
                                                target_identifiers=plex_episode_identifiers,
                                                series_identifiers=plex_show_identifiers,
                                                target_item_id=target_item_id,
                                                reason="progress already matches",
                                            )
                                            break
                                        msg = f"Plex [{self.server_settings.name}]: {plex_show.title} {plex_episode.title} as partially watched for {floor(stored_ep.status.time / 60_000)} minutes for {user.title} in {library_name}"
                                        if not dryrun:
                                            try:
                                                plex_episode.updateTimeline(
                                                    stored_ep.status.time
                                                )
                                                record_pending_sync(
                                                    self.env,
                                                    stored_ep,
                                                    self.server_settings.name,
                                                    MediaItem(
                                                        identifiers=plex_episode_identifiers,
                                                        status=stored_ep.status,
                                                    ),
                                                )
                                            except Exception as e:  # noqa: BLE001
                                                logger.error(
                                                    f"Plex: Failed to update {plex_show.title} {plex_episode.title} timeline, Error: {_error_reason(e)}"
                                                )
                                                add_outcome(
                                                    "failed",
                                                    stored_ep,
                                                    completed=False,
                                                    series_identifiers=stored_series.identifiers,
                                                    target_item_id=target_item_id,
                                                    reason=_error_reason(e),
                                                )
                                                continue

                                        logger.success(
                                            f"{'[DRYRUN] ' if dryrun else ''}{msg}"
                                        )
                                        log_marked(
                                            "Plex",
                                            plex_server.friendlyName,
                                            user.title,
                                            library_name,
                                            plex_show.title,
                                            plex_episode.title,
                                            stored_ep.status.time,
                                            mark_file=self.app_settings.mark_file,
                                        )
                                        add_outcome(
                                            "skipped" if dryrun else "applied",
                                            stored_ep,
                                            completed=False,
                                            target_identifiers=plex_episode_identifiers,
                                            series_identifiers=plex_show_identifiers,
                                            target_item_id=target_item_id,
                                            reason="dry-run" if dryrun else None,
                                        )
                                    break  # Found a matching episode.
                        break  # Found a matching show.

            for series_index, stored_series in enumerate(library_data.series):
                for episode_index, stored_ep in enumerate(stored_series.episodes):
                    if (series_index, episode_index) not in matched_episodes:
                        add_outcome(
                            "skipped",
                            stored_ep,
                            series_identifiers=stored_series.identifiers,
                            reason="media not found",
                        )

        return outcomes

    def _resolve_local_users(
        self, source_server: str, source_user: str
    ) -> list[MyPlexUser | MyPlexAccount]:
        """
        Resolve a source-server username to every matching Plex user object.

        Candidate names on this Plex server are produced by the settings
        model (sync_targets_for_user — explicit user_mappings aliases plus the
        implicit same-username fallback). Every candidate that matches one of
        this server's actual users is returned so one-to-many mappings reach
        every target account.
        """
        this_server = self.server_settings.name
        candidates = self.app_settings.sync_targets_for_user(
            source_server, source_user, this_server
        )
        candidates_normalized = {normalize_name(c) for c in candidates}
        matched: list[MyPlexUser | MyPlexAccount] = []

        for plex_user in self.users:
            username_title = plex_user.username if plex_user.username else plex_user.title
            if normalize_name(username_title) in candidates_normalized:
                matched.append(plex_user)

        return matched

    def _resolve_local_libraries(
        self,
        source_server: str,
        source_library: str,
        available_titles: list[str],
    ) -> list[str]:
        """
        Resolve a source-server library name to every matching library title.

        Mirrors _resolve_local_users: every candidate present in
        `available_titles` is returned, preserving the actual title casing as
        this server reports it.
        """
        this_server = self.server_settings.name
        candidates = self.app_settings.sync_targets_for_library(
            source_server, source_library, this_server
        )

        normalized_titles = {
            normalize_name(title): title for title in available_titles
        }
        matched: list[str] = []
        for candidate in candidates:
            actual = normalized_titles.get(normalize_name(candidate))
            if actual is not None:
                matched.append(actual)

        return matched

    def update_watched(
        self,
        watched_list: dict[str, UserData] | list[WatchedUpdate],
        source_server_name: str,
    ) -> list[WatchedWriteOutcome]:
        """
        Apply watch state from `watched_list` onto this Plex server.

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
            source_user = update.source_user
            if not self.app_settings.should_sync_user(
                source_user, source_server_name, self.server_settings.name
            ):
                logger.debug(f"Plex: {source_user} (from {source_server_name}) skipped")
                continue

            target_user_normalized = normalize_name(update.target_user)
            plex_users = [
                plex_user
                for plex_user in self._resolve_local_users(
                    source_server_name, source_user
                )
                if normalize_name(
                    plex_user.username if plex_user.username else plex_user.title
                )
                == target_user_normalized
            ]
            if not plex_users:
                logger.info(
                    f"Plex: {source_user} (from {source_server_name}) not found on this server, skipping",
                )
                continue

            for plex_user in plex_users:
                if self.admin_user == plex_user:
                    plex_server = self.plex
                else:
                    if not isinstance(plex_user, MyPlexUser):
                        logger.error(f"Plex: {plex_user} failed to get PlexUser")
                        continue

                    token = plex_user.get_token(self.plex.machineIdentifier)
                    if token:
                        plex_server = PlexServer(
                            self.base_url,
                            token,
                            session=self.session,
                        )
                    else:
                        logger.error(
                            f"Plex: Failed to get token for {plex_user.title}, skipping",
                        )
                        continue

                if not plex_server:
                    logger.error(f"Plex: {plex_user} Failed to get PlexServer")
                    continue

                library_list = plex_server.library.sections()
                available_titles = [section.title for section in library_list]
                library_types = {
                    section.title: getattr(section, "type", None)
                    for section in library_list
                }

                resolved_libraries = [
                    library_name
                    for library_name in self._resolve_local_libraries(
                        source_server_name,
                        update.source_library,
                        available_titles,
                    )
                    if normalize_name(library_name)
                    == normalize_name(update.target_library)
                ]
                if not resolved_libraries:
                    logger.info(
                        f"Plex: Library {update.source_library} (from {source_server_name}) not found in library list",
                    )
                    continue

                for resolved_library in resolved_libraries:
                    if not self.app_settings.should_sync_scope(
                        source_user,
                        update.source_library,
                        source_server_name,
                        self.server_settings.name,
                        library_type=update.library_data.library_type,
                        target_library_type=library_types.get(resolved_library),
                    ):
                        continue
                    try:
                        outcomes = self.update_user_watched(
                            plex_user,
                            plex_server,
                            update.library_data,
                            resolved_library,
                            dryrun,
                        )
                        if outcomes:
                            write_outcomes.extend(outcomes)

                    except Exception as e:  # noqa: BLE001
                        logger.error(
                            "Plex [{}]: Failed to update watched for {} in {}: {}",
                            self.server_settings.name,
                            plex_user.title,
                            resolved_library,
                            e,
                        )
                        continue

        return write_outcomes
