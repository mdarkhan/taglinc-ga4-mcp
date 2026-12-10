"""Shared test isolation: no test may touch the real OS keyring or user config dir."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import keyring
import keyring.backend
import keyring.errors
import pytest

# Fake values shaped like real Google credentials. They are canaries: tests assert
# they never appear in output, logs or MCP responses. They are not real secrets.
CANARY_REFRESH = "1//0CANARYrefreshTOKENmustNEVERleak-xyz"
CANARY_CLIENT_SECRET = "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eak"
CANARY_CLIENT_ID = "1234567890-canary.apps.googleusercontent.com"

READ_TOOLS = frozenset(
    {
        "ga4_server_info",
        "ga4_list_accounts",
        "ga4_list_properties",
        "ga4_get_property",
        "ga4_list_data_streams",
        "ga4_list_custom_definitions",
        "ga4_list_key_events",
        "ga4_list_google_ads_links",
        "ga4_get_metadata",
    }
)
ANALYZE_TOOLS = frozenset(
    {
        "ga4_run_report",
        "ga4_realtime_report",
        "ga4_check_compatibility",
        "ga4_overview",
        "ga4_landing_pages",
        "ga4_traffic_acquisition",
        "ga4_event_report",
        "ga4_key_event_report",
        "ga4_ecommerce_report",
        "ga4_compare_periods",
        "ga4_property_diagnostics",
    }
)
DEFAULT_TOOLS = READ_TOOLS | ANALYZE_TOOLS


class FakeKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        try:
            del self.items[(service, username)]
        except KeyError:
            raise keyring.errors.PasswordDeleteError("not found") from None


@pytest.fixture(autouse=True)
def fake_keyring() -> Iterator[FakeKeyring]:
    previous = keyring.get_keyring()
    fake = FakeKeyring()
    keyring.set_keyring(fake)
    try:
        yield fake
    finally:
        keyring.set_keyring(previous)


@dataclass
class FakeDialog:
    """Stands in for the native approval dialog so tests never open a real window."""

    answer: str = "approved"
    asked: list[tuple[str, str]] = field(default_factory=list)

    def ask(self, title: str, message: str) -> str:
        self.asked.append((title, message))
        return self.answer


@pytest.fixture(autouse=True)
def dialog(monkeypatch: pytest.MonkeyPatch) -> FakeDialog:
    fake = FakeDialog()
    monkeypatch.setattr(
        "taglinc_ga4_mcp.safety.approval.DialogApprover.ask",
        lambda self, title, message: fake.ask(title, message),
    )
    return fake


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for name in (
        "TAGLINC_GA4_CAPABILITIES",
        "TAGLINC_GA4_PROFILE",
        "TAGLINC_GA4_DEMO",
        "TAGLINC_GA4_DEFAULT_PROPERTY",
        "TAGLINC_GA4_CREDENTIAL_STORE",
        "TAGLINC_LOG_LEVEL",
        "TAGLINC_GA4_WRITE_APPROVAL",
    ):
        monkeypatch.delenv(name, raising=False)
    config_dir = tmp_path / "config"
    monkeypatch.setenv("TAGLINC_GA4_CONFIG_DIR", str(config_dir))
    # Make sure no real Google ADC is picked up by accident.
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "no-adc.json"))
    return config_dir


@pytest.fixture
def client_secrets_file(tmp_path: Path) -> Path:
    path = tmp_path / "client_secret.json"
    installed = {
        "client_id": CANARY_CLIENT_ID,
        "client_secret": CANARY_CLIENT_SECRET,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }
    path.write_text(json.dumps({"installed": installed}), encoding="utf-8")
    return path
