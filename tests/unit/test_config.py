from __future__ import annotations

import pytest

from taglinc_ga4_mcp.config import (
    DEFAULT_CAPABILITIES,
    Capability,
    ConfigError,
    load_settings,
    normalize_property_id,
    parse_capabilities,
)


def test_defaults_are_read_only() -> None:
    settings = load_settings({})
    assert settings.profile == "default"
    assert settings.capabilities == DEFAULT_CAPABILITIES
    assert settings.writes_enabled is False
    assert settings.demo is False
    assert settings.default_property is None
    assert settings.log_level == "INFO"


def test_parse_capabilities_normalizes_case_space_and_duplicates() -> None:
    caps = parse_capabilities(" READ, analyze ,read,create ")
    assert caps == {Capability.READ, Capability.ANALYZE, Capability.CREATE}


@pytest.mark.parametrize("raw", ["", " , ", "read,publish", "analyze"])
def test_parse_capabilities_rejects_invalid(raw: str) -> None:
    with pytest.raises(ConfigError):
        parse_capabilities(raw)


def test_write_groups_enable_writes() -> None:
    settings = load_settings({"TAGLINC_GA4_CAPABILITIES": "read,analyze,update"})
    assert settings.writes_enabled is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("123456789", "properties/123456789"), (" properties/42 ", "properties/42")],
)
def test_normalize_property_id(raw: str, expected: str) -> None:
    assert normalize_property_id(raw) == expected


@pytest.mark.parametrize("raw", ["abc", "properties/", "properties/12a", "accounts/1"])
def test_normalize_property_id_rejects_bad_ids(raw: str) -> None:
    with pytest.raises(ConfigError):
        normalize_property_id(raw)


@pytest.mark.parametrize(("raw", "expected"), [("1", True), ("TRUE", True), ("off", False)])
def test_demo_flag(raw: str, expected: bool) -> None:
    assert load_settings({"TAGLINC_GA4_DEMO": raw}).demo is expected


def test_demo_flag_rejects_garbage() -> None:
    with pytest.raises(ConfigError):
        load_settings({"TAGLINC_GA4_DEMO": "maybe"})


@pytest.mark.parametrize("profile", ["../etc", "a b", "-leading", "x" * 65])
def test_profile_name_validated(profile: str) -> None:
    with pytest.raises(ConfigError):
        load_settings({"TAGLINC_GA4_PROFILE": profile})


def test_log_level_validated_and_uppercased() -> None:
    assert load_settings({"TAGLINC_LOG_LEVEL": "debug"}).log_level == "DEBUG"
    with pytest.raises(ConfigError):
        load_settings({"TAGLINC_LOG_LEVEL": "verbose"})


def test_default_property_loaded() -> None:
    settings = load_settings({"TAGLINC_GA4_DEFAULT_PROPERTY": "987"})
    assert settings.default_property == "properties/987"
