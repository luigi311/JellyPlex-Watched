from loguru import logger

from src.emby import Emby
from src.jellyfin import Jellyfin
from src.plex import Plex
from src.settings import AppSettings, EmbySettings, JellyfinSettings, PlexSettings


def generate_server_connections(settings: AppSettings) -> list[Plex | Jellyfin | Emby]:
    servers: list[Plex | Jellyfin | Emby] = []

    for server in settings.all_servers:
        try:
            if isinstance(server, PlexSettings):
                plex_server = Plex(
                    app_settings=settings,
                    server_settings=server,
                )

                logger.debug(f"Plex Server info: {plex_server.info()}")
                servers.append(plex_server)

            elif isinstance(server, JellyfinSettings):
                jellyfin_server = Jellyfin(
                    app_settings=settings,
                    server_settings=server,
                )
                logger.debug(
                    f"Jellyfin Server info: {jellyfin_server.server_name}: {jellyfin_server.server_version}"
                )
                servers.append(jellyfin_server)
            elif isinstance(server, EmbySettings):
                emby_server = Emby(
                    app_settings=settings,
                    server_settings=server,
                )
                logger.debug(
                    f"Emby Server info: {emby_server.server_name}: {emby_server.server_version}"
                )
                servers.append(emby_server)
            else:
                msg = f"Invalid server type: {type(server)}"
                raise TypeError(msg)
        except Exception as error:  # noqa: BLE001 - One unreachable server must not stop the others from syncing.
            logger.error(
                f"Skipping server {server.name} for this run, failed to connect: {error}"
            )

    if settings.all_servers and not servers:
        raise ConnectionError("Failed to connect to any of the configured servers")

    return servers
