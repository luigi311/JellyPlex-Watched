"""Get a Plex token for JellyPlex-Watched with Plex's PIN flow.

``python main.py login plex`` calls :func:`login_plex`, which asks plex.tv for a
four-character code, waits while the user enters it at https://plex.tv/link,
and returns the token of the new device. The token belongs to a device of its
own, so it does not expire like a Plex Web token, and plexapi's client details
never land on the Plex Media Server's own device record (#374).

Instructions go to stderr and main.py prints only the token to stdout, so the
token can be captured with shell redirection. Nothing is logged or written to
disk. Failures raise :class:`LoginError`.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Protocol, TextIO

import requests
from plexapi.myplex import MyPlexPinLogin

from src.plex_identity import PRODUCT, identity_headers

LINK_URL = "https://plex.tv/link"
USER_URL = "https://plex.tv/api/v2/user"
# plex.tv keeps a four-character PIN for 15 minutes.
PIN_LIFETIME_SECONDS = 900
POLL_INTERVAL_SECONDS = 2
REQUEST_TIMEOUT_SECONDS = 15


class LoginError(Exception):
    """The login didn't produce a token. The message says why."""


class PinLogin(Protocol):
    token: str | None
    expired: bool

    @property
    def pin(self) -> str | None:
        """The four-character code to enter at plex.tv/link."""

    def checkLogin(self) -> bool:
        """Return True once the code has been entered and a token is ready."""


def plex_headers(client_identifier: str) -> dict[str, str]:
    """Identify the new device as JellyPlex-Watched in Plex's device list."""
    return {**identity_headers(), "X-Plex-Client-Identifier": client_identifier}


def plex_account_name(headers: dict[str, str], token: str) -> str | None:
    """Return the linked account's name, or None if plex.tv doesn't say."""
    try:
        response = requests.get(
            USER_URL,
            headers={**headers, "X-Plex-Token": token, "Accept": "application/json"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        account = response.json()
    except (requests.RequestException, ValueError):
        return None
    name = account.get("username") or account.get("title")
    return name if isinstance(name, str) and name else None


def login_plex(
    *,
    stderr: TextIO,
    pin_login_factory: Callable[..., PinLogin] = MyPlexPinLogin,
    account_name: Callable[[dict[str, str], str], str | None] = plex_account_name,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    timeout: float = PIN_LIFETIME_SECONDS,
) -> str:
    """Link a new JellyPlex-Watched device to a Plex account and return its token.

    Instructions and progress go to ``stderr``. Raises :class:`LoginError` if
    plex.tv gives no code, the code expires, or no token comes back.
    """
    headers = plex_headers(f"jellyplex-watched-{uuid.uuid4()}")
    pin_login = pin_login_factory(headers=headers)

    # plexapi raises several kinds of request error here; report any of them.
    try:
        code = pin_login.pin
    except Exception as error:
        raise LoginError(f"could not get a code from plex.tv: {error}") from error
    if not code:
        raise LoginError("could not get a code from plex.tv")

    print(
        f"Go to {LINK_URL}, sign in with the Plex account that owns the server,\n"
        f"and enter this code: {code}\n"
        f"Waiting up to {round(timeout / 60)} minutes. Press Ctrl-C to cancel.",
        file=stderr,
        flush=True,
    )

    deadline = monotonic() + timeout
    while not pin_login.checkLogin():
        if pin_login.expired or monotonic() >= deadline:
            raise LoginError(
                "the code expired or plex.tv stopped answering; run the command again"
            )
        sleep(POLL_INTERVAL_SECONDS)

    token = pin_login.token
    if not token:
        raise LoginError("plex.tv accepted the code but returned no token")

    name = account_name(headers, token)
    linked = f"Linked to the Plex account {name}." if name else "Linked."
    print(
        f"{linked} Plex lists this login under Authorized Devices as {PRODUCT}.\n"
        "Put the token below on the Plex server's `token:` line in config.yaml,\n"
        "or pass it with JPW_SERVER_TOKENS. Keep it private: it works like a password.",
        file=stderr,
        flush=True,
    )
    return token
