"""Get a Plex token for JellyPlex-Watched with Plex's PIN flow.

``python main.py login plex`` asks plex.tv for a four-character code, waits
while the user enters it at https://plex.tv/link, and prints the token of the
new device. The token belongs to a device of its own, so it does not expire
like a Plex Web token, and plexapi's client details never land on the Plex
Media Server's own device record (#374).

Only the token goes to stdout; everything else goes to stderr, so the token can
be captured with shell redirection. Nothing is logged or written to disk.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from collections.abc import Callable, Sequence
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
    stdout: TextIO,
    stderr: TextIO,
    pin_login_factory: Callable[..., PinLogin] = MyPlexPinLogin,
    account_name: Callable[[dict[str, str], str], str | None] = plex_account_name,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    timeout: float = PIN_LIFETIME_SECONDS,
) -> int:
    headers = plex_headers(f"jellyplex-watched-{uuid.uuid4()}")
    pin_login = pin_login_factory(headers=headers)

    try:
        code = pin_login.pin
    except Exception as error:  # noqa: BLE001 - plexapi raises several request errors.
        print(f"Could not get a code from plex.tv: {error}", file=stderr)
        return 1
    if not code:
        print("Could not get a code from plex.tv.", file=stderr)
        return 1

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
            print(
                "The code expired or plex.tv stopped answering. Run the command again.",
                file=stderr,
            )
            return 1
        sleep(POLL_INTERVAL_SECONDS)

    token = pin_login.token
    if not token:
        print("plex.tv accepted the code but returned no token.", file=stderr)
        return 1

    name = account_name(headers, token)
    linked = f"Linked to the Plex account {name}." if name else "Linked."
    print(
        f"{linked} Plex lists this login under Authorized Devices as {PRODUCT}.\n"
        "Put the token below on the Plex server's `token:` line in config.yaml,\n"
        "or pass it with JPW_SERVER_TOKENS. Keep it private: it works like a password.",
        file=stderr,
        flush=True,
    )
    print(token, file=stdout, flush=True)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py login",
        description="Get a token for JellyPlex-Watched by linking it to a media server account.",
    )
    services = parser.add_subparsers(dest="service", required=True, metavar="SERVICE")
    services.add_parser(
        "plex",
        help="link with a code at plex.tv/link and print a Plex token",
        description=(
            "Link JellyPlex-Watched to your Plex account with a code entered at "
            f"{LINK_URL}, then print the token of the new device."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.service != "plex":  # pragma: no cover - argparse limits the choices.
        return 2
    try:
        return login_plex(stdout=sys.stdout, stderr=sys.stderr)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
