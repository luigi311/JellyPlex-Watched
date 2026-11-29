from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import plex as plex_module


class _SensitiveError(RuntimeError):
    pass


def test_error_reason_exposes_only_the_exception_class() -> None:
    error = _SensitiveError("failed url=http://plex:32400 X-Plex-Token=***")

    assert plex_module._error_reason(error) == "_SensitiveError"
    assert "secret" not in plex_module._error_reason(error)


def test_login_failure_logs_error_type_not_message(monkeypatch: pytest.MonkeyPatch) -> None:
    log = Mock()
    monkeypatch.setattr(plex_module, "logger", log)

    def fail(*_args: object, **_kwargs: object) -> object:
        raise _SensitiveError("password=hunter2 for user alice")

    monkeypatch.setattr(plex_module, "MyPlexAccount", fail)
    adapter = object.__new__(plex_module.Plex)
    adapter.session = Mock()

    with pytest.raises(_SensitiveError):
        adapter.login(None, None, "alice", "hunter2", "plex-main")

    logged = " ".join(str(call) for call in log.error.call_args_list)
    assert "_SensitiveError" in logged
    assert "hunter2" not in logged
    assert "password=" not in logged


def test_get_watched_failure_logs_error_type_not_message(monkeypatch: pytest.MonkeyPatch) -> None:
    log = Mock()
    monkeypatch.setattr(plex_module, "logger", log)
    adapter = object.__new__(plex_module.Plex)
    user = SimpleNamespace(username="alice", title="alice")
    adapter.admin_user = user
    adapter.plex = Mock()
    adapter.plex.library.sections.side_effect = _SensitiveError(
        "url=http://plex:32400/?X-Plex-Token=***"
    )

    result = adapter.get_watched([user], ["Movies"])

    assert result == {}
    logged = " ".join(str(call) for call in log.error.call_args_list)
    assert "_SensitiveError" in logged
    assert "token=secret" not in logged
