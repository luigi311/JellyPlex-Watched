"""How JellyPlex-Watched identifies itself to Plex.

plexapi sends the same client headers with every request, to plex.tv and to
Plex Media Server. By default they describe plexapi itself: product
``PlexAPI``, plexapi's version, and the machine's hostname as the device name.
plex.tv records those details on the device that the token belongs to, so
JellyPlex-Watched's device in the account's Authorized Devices list would
otherwise show the container's hostname and plexapi's version.
"""

from __future__ import annotations

import tomllib
from functools import cache
from pathlib import Path

import plexapi

PRODUCT = "JellyPlex-Watched"

# plexapi config keys (PLEXAPI_HEADER_* environment variables or
# ~/.config/plexapi/config.ini) that already set each header. A value set
# there wins over JellyPlex-Watched's own.
_PLEXAPI_CONFIG_KEYS = {
    "X-Plex-Product": "header.product",
    "X-Plex-Device-Name": "header.device_name",
    "X-Plex-Version": "header.version",
}

_PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


@cache
def jpw_version() -> str | None:
    """JellyPlex-Watched's version from pyproject.toml, if it can be read."""
    try:
        with _PYPROJECT.open("rb") as file:
            version = tomllib.load(file)["project"]["version"]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        return None
    return version if isinstance(version, str) and version else None


def identity_headers() -> dict[str, str]:
    """Client headers that name JellyPlex-Watched as the product and device.

    A header the user set through plexapi's own configuration keeps that
    value, so ``login plex`` and the sync send the same identity.
    """
    defaults = {"X-Plex-Product": PRODUCT, "X-Plex-Device-Name": PRODUCT}
    version = jpw_version()
    if version:
        defaults["X-Plex-Version"] = version

    headers: dict[str, str] = {}
    for header, config_key in _PLEXAPI_CONFIG_KEYS.items():
        configured = plexapi.CONFIG.get(config_key)
        if configured is not None:
            headers[header] = str(configured)
        elif header in defaults:
            headers[header] = defaults[header]
    return headers


def apply_to_plexapi() -> None:
    """Send JellyPlex-Watched's identity on every plexapi request.

    plexapi's request code shares one ``BASE_HEADERS`` dict, so it is updated
    in place, the same way ``plexapi.sync`` adjusts it.
    """
    plexapi.BASE_HEADERS.update(identity_headers())
