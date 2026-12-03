import argparse
import sys

from pydantic import ValidationError
from pydantic_settings import SettingsError
from yaml import YAMLError


def _format_startup_error(error: Exception) -> str:
    if isinstance(error, ValidationError):
        details = []
        for detail in error.errors(include_context=False, include_input=False):
            location = ".".join(str(part) for part in detail["loc"]) or "configuration"
            details.append(f"{location}: {detail['msg']}")
        return "configuration validation failed: " + "; ".join(details)

    if isinstance(error, SettingsError):
        return "configuration source error; check environment, dotenv, and YAML values"

    if isinstance(error, YAMLError):
        mark = getattr(error, "problem_mark", None)
        if mark is not None:
            return (
                "invalid YAML configuration at "
                f"line {mark.line + 1}, column {mark.column + 1}"
            )
        return "invalid YAML configuration"

    return "configuration failed to load"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main",
        description=(
            "Sync watched status between Plex, Jellyfin and Emby. "
            "Run without a command to start syncing."
        ),
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    login = commands.add_parser(
        "login",
        help="link JellyPlex-Watched to a server account and print its token",
        description=(
            "Link JellyPlex-Watched to a server account and print the token of the "
            "new device. For plex, enter the code it shows at https://plex.tv/link."
        ),
    )
    login.add_argument(
        "server", choices=["plex"], help="the type of server to log in to"
    )
    return parser


def _login(server: str) -> int:
    from src.login import LoginError, login_plex

    if server != "plex":  # pragma: no cover - argparse limits the choices.
        raise ValueError(f"unsupported server: {server}")
    try:
        token = login_plex(stderr=sys.stderr)
    except LoginError as error:
        print(f"Login failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    # Only the token goes to stdout, so `main.py login plex > plex.token` works.
    print(token, flush=True)
    return 0


if __name__ == "__main__":
    # Check python version 3.12 or higher
    if not (3, 12) <= tuple(map(int, sys.version_info[:2])):
        print("This script requires Python 3.12 or higher")
        sys.exit(1)

    args = _parser().parse_args()

    # `login` gets a token and exits. It runs before any configuration is
    # loaded, so it works before config.yaml exists.
    if args.command == "login":
        sys.exit(_login(args.server))

    from src.main import main

    try:
        main()
    except (ValidationError, SettingsError, YAMLError) as error:
        print(f"Startup error: {_format_startup_error(error)}", file=sys.stderr)
        sys.exit(1)
