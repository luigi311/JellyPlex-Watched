from __future__ import annotations

from unittest.mock import Mock

import pytest
from conftest import settings_override

from src import plex as plex_module


class _PagedSection:
    def __init__(self, total: int) -> None:
        self.total = total
        self.calls: list[dict[str, object]] = []

    def search(self, **kwargs: object) -> list[object]:
        self.calls.append(dict(kwargs))
        if not kwargs:
            return list(range(self.total))
        start = int(kwargs.get("container_start", 0))
        size = int(kwargs.get("container_size", 1000))
        return list(range(start, min(start + size, self.total)))


def test_default_settings_search_is_unbounded_zero_arg() -> None:
    section = _PagedSection(1500)
    result = plex_module._search_library_items(section, settings_override())

    assert len(result) == 1500
    assert section.calls == [{}]


def test_page_size_visits_every_item_without_truncation_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    log = Mock()
    monkeypatch.setattr(plex_module, "logger", log)
    section = _PagedSection(1500)
    settings = settings_override(plex_library_page_size=500)

    result = plex_module._search_library_items(section, settings)

    assert len(result) == 1500
    assert result[0] == 0
    assert result[-1] == 1499
    assert [c["container_start"] for c in section.calls] == [0, 500, 1000, 1500]
    assert not log.warning.called


def test_page_size_cap_truncates_and_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    log = Mock()
    monkeypatch.setattr(plex_module, "logger", log)
    section = _PagedSection(1500)
    settings = settings_override(plex_library_max_items=1000)

    result = plex_module._search_library_items(section, settings)

    assert len(result) == 1000
    assert log.warning.called
    assert "truncat" in " ".join(str(c) for c in log.warning.call_args_list).lower()
