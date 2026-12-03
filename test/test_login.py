from __future__ import annotations

import runpy
import sys
from io import StringIO
from pathlib import Path
from typing import Any, ClassVar, TextIO

import plexapi
import pytest
import requests

from src import login

ROOT = Path(__file__).resolve().parents[1]
# What the fake plex.tv hands back for the new device.
LINKED_DEVICE = "new-device-token"


@pytest.fixture(autouse=True)
def default_plexapi_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ignore PLEXAPI_HEADER_* variables and a developer's plexapi config.ini."""
    for name in (
        "PLEXAPI_HEADER_PRODUCT",
        "PLEXAPI_HEADER_DEVICE_NAME",
        "PLEXAPI_HEADER_VERSION",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(plexapi.CONFIG, "data", {})


class FakePinLogin:
    """Stands in for plexapi's MyPlexPinLogin so no test reaches plex.tv."""

    instances: ClassVar[list[FakePinLogin]] = []

    def __init__(
        self,
        *,
        headers: dict[str, str],
        code: str | None = "ABCD",
        linked_after: int | None = 2,
        token: str | None = LINKED_DEVICE,
        expire_after: int | None = None,
        pin_error: Exception | None = None,
    ) -> None:
        self.headers = headers
        self._code = code
        self._linked_after = linked_after
        self._final_token = token
        self._expire_after = expire_after
        self._pin_error = pin_error
        self.checks = 0
        self.token: str | None = None
        self.expired = False
        FakePinLogin.instances.append(self)

    @property
    def pin(self) -> str | None:
        if self._pin_error:
            raise self._pin_error
        return self._code

    def checkLogin(self) -> bool:
        self.checks += 1
        if self._expire_after is not None and self.checks >= self._expire_after:
            self.expired = True
            return False
        if self._linked_after is not None and self.checks >= self._linked_after:
            self.token = self._final_token
            return True
        return False


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _run(clock: Clock | None = None, **fake_options) -> tuple[str, str, Clock]:
    FakePinLogin.instances.clear()
    stderr, clock = StringIO(), clock or Clock()

    def factory(*, headers: dict[str, str]) -> FakePinLogin:
        return FakePinLogin(headers=headers, **fake_options)

    token = login.login_plex(
        stderr=stderr,
        pin_login_factory=factory,
        account_name=lambda headers, token: "plexowner",
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    return token, stderr.getvalue(), clock


def test_login_returns_the_token_and_keeps_it_out_of_stderr() -> None:
    token, stderr, clock = _run()

    assert token == LINKED_DEVICE
    assert LINKED_DEVICE not in stderr
    assert "https://plex.tv/link" in stderr
    assert "ABCD" in stderr
    assert "plexowner" in stderr
    assert clock.sleeps == [login.POLL_INTERVAL_SECONDS]


def test_login_identifies_a_new_jellyplex_watched_device() -> None:
    _run()
    first = FakePinLogin.instances[0].headers
    _run()
    second = FakePinLogin.instances[0].headers

    assert first["X-Plex-Product"] == "JellyPlex-Watched"
    assert first["X-Plex-Device-Name"] == "JellyPlex-Watched"
    assert first["X-Plex-Client-Identifier"].startswith("jellyplex-watched-")
    assert first["X-Plex-Client-Identifier"] != second["X-Plex-Client-Identifier"]
    assert "X-Plex-Token" not in first


def test_login_keeps_identity_headers_set_in_plexapi_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLEXAPI_HEADER_DEVICE_NAME", "my-sync-box")

    _run()

    headers = FakePinLogin.instances[0].headers
    assert headers["X-Plex-Device-Name"] == "my-sync-box"
    assert headers["X-Plex-Product"] == "JellyPlex-Watched"


def test_login_gives_up_when_the_pin_lifetime_runs_out() -> None:
    clock = Clock()

    with pytest.raises(login.LoginError, match="expired"):
        _run(clock, linked_after=None)

    assert clock.now >= login.PIN_LIFETIME_SECONDS


def test_login_stops_when_plex_tv_reports_the_pin_expired() -> None:
    clock = Clock()

    with pytest.raises(login.LoginError, match="run the command again"):
        _run(clock, linked_after=None, expire_after=3)

    assert len(clock.sleeps) == 2


def test_login_raises_when_plex_tv_gives_no_code() -> None:
    offline = requests.ConnectionError("offline")

    with pytest.raises(login.LoginError, match="could not get a code") as error:
        _run(pin_error=offline)

    assert error.value.__cause__ is offline


def test_login_raises_when_plex_tv_returns_no_token() -> None:
    with pytest.raises(login.LoginError, match="no token"):
        _run(token=None)


def test_login_omits_the_account_name_when_plex_tv_does_not_give_one() -> None:
    FakePinLogin.instances.clear()
    stderr, clock = StringIO(), Clock()

    token = login.login_plex(
        stderr=stderr,
        pin_login_factory=lambda *, headers: FakePinLogin(headers=headers),
        account_name=lambda headers, token: None,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert token == LINKED_DEVICE
    assert stderr.getvalue().count("Linked.") == 1


def test_account_name_sends_the_new_token_with_the_device_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict[str, object] = {}

    class Response:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, str]:
            return {"username": "plexowner", "title": "Plex Owner"}

    def fake_get(url: str, *, headers: dict[str, str], timeout: float) -> Response:
        sent.update(url=url, headers=headers, timeout=timeout)
        return Response()

    monkeypatch.setattr(login.requests, "get", fake_get)
    headers = login.plex_headers("jellyplex-watched-test")

    assert login.plex_account_name(headers, LINKED_DEVICE) == "plexowner"
    assert sent["url"] == login.USER_URL
    assert sent["headers"] == {
        **headers,
        "X-Plex-Token": LINKED_DEVICE,
        "Accept": "application/json",
    }


def test_account_name_is_optional_when_plex_tv_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_get(*args, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(login.requests, "get", failing_get)

    assert login.plex_account_name(login.plex_headers("x"), "token") is None


@pytest.fixture
def entry() -> dict[str, Any]:
    """main.py's functions, loaded without running its __main__ block."""
    return runpy.run_path(str(ROOT / "main.py"), run_name="jpw_entry")


def test_main_parser_accepts_login_for_plex_only(
    entry: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    parser = entry["_parser"]()

    assert parser.prog == "main"
    assert parser.parse_args([]).command is None
    args = parser.parse_args(["login", "plex"])
    assert (args.command, args.server) == ("login", "plex")

    with pytest.raises(SystemExit) as exit_info:
        parser.parse_args(["login", "jellyfin"])
    assert exit_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_main_login_prints_only_the_token_on_stdout(
    entry: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def linked(*, stderr: TextIO) -> str:
        print("instructions", file=stderr)
        return LINKED_DEVICE

    monkeypatch.setattr(login, "login_plex", linked)

    assert entry["_login"]("plex") is None
    captured = capsys.readouterr()
    assert captured.out == f"{LINKED_DEVICE}\n"
    assert LINKED_DEVICE not in captured.err


def test_main_login_reports_a_login_error(
    entry: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def failed(*, stderr: TextIO) -> str:
        raise login.LoginError("the code expired")

    monkeypatch.setattr(login, "login_plex", failed)

    with pytest.raises(SystemExit) as exit_info:
        entry["_login"]("plex")

    # SystemExit with a message prints it to stderr and exits with status 1.
    assert exit_info.value.code == "Login failed: the code expired"
    assert capsys.readouterr().out == ""


def test_main_login_cancels_cleanly_on_ctrl_c(
    entry: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def interrupted(*, stderr: TextIO) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(login, "login_plex", interrupted)

    with pytest.raises(SystemExit) as exit_info:
        entry["_login"]("plex")

    assert exit_info.value.code == 130
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Cancelled" in captured.err


def test_main_py_runs_login_without_loading_configuration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import src.main
    import src.settings

    def no_settings(*args, **kwargs):
        raise AssertionError("login must not load the configuration or sync")

    monkeypatch.setattr(src.settings, "load_settings", no_settings)
    monkeypatch.setattr(src.main, "main", no_settings)
    monkeypatch.setattr(sys, "argv", ["main.py", "login", "plex", "--help"])

    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(ROOT / "main.py"), run_name="__main__")

    assert exit_info.value.code == 0
    assert "plex.tv/link" in capsys.readouterr().out


def test_main_py_exits_zero_after_printing_the_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def linked(*, stderr: TextIO) -> str:
        print("Enter the code at https://plex.tv/link", file=stderr)
        return LINKED_DEVICE

    monkeypatch.setattr(login, "login_plex", linked)
    monkeypatch.setattr(sys, "argv", ["main.py", "login", "plex"])

    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(ROOT / "main.py"), run_name="__main__")

    assert exit_info.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == f"{LINKED_DEVICE}\n"
    assert "plex.tv/link" in captured.err
