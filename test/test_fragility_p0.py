"""P0 fragility tests: config/entrypoint startup safety.

Covers P0-3: legacy USER_MAPPING / LIBRARY_MAPPING values that fail both the
JSON and the legacy-pair parse must log a warning instead of silently
dropping identities, while empty input still returns {} without a warning.
Valid JSON (JSON-ish and Pythonic) and ``name:alias`` pairs must still parse.
"""

from __future__ import annotations

from loguru import logger

from src.legacy_settings import _parse_dict_mapping

_WARN_PREFIX = "Could not parse mapping value"


def _capture_warnings() -> tuple[list[str], int]:
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    return messages, sink_id


def test_parse_dict_mapping_empty_input_returns_empty_silently() -> None:
    messages, sink_id = _capture_warnings()
    try:
        assert _parse_dict_mapping(None) == {}
        assert _parse_dict_mapping("") == {}
        assert _parse_dict_mapping("   ") == {}
    finally:
        logger.remove(sink_id)
    assert not messages


def test_parse_dict_mapping_valid_json() -> None:
    assert _parse_dict_mapping('{"Username": "User", "Second User": "User Dos"}') == {
        "Username": "User",
        "Second User": "User Dos",
    }


def test_parse_dict_mapping_pythonic_json() -> None:
    assert _parse_dict_mapping("{'a': 'b', 'c': 'd'}") == {"a": "b", "c": "d"}


def test_parse_dict_mapping_legacy_pairs() -> None:
    assert _parse_dict_mapping("a:b; c:d") == {"a": "b", "c": "d"}
    assert _parse_dict_mapping("a:b,c:d") == {"a": "b", "c": "d"}


def test_parse_dict_mapping_malformed_non_empty_logs_warning_and_returns_empty() -> (
    None
):
    malformed = ["hello world", "{hello}", "[1, 2]", "garbage text"]
    messages, sink_id = _capture_warnings()
    try:
        for value in malformed:
            assert _parse_dict_mapping(value) == {}
    finally:
        logger.remove(sink_id)

    assert len(messages) == len(malformed), messages
    assert all(_WARN_PREFIX in message for message in messages), messages
