from __future__ import annotations

from taglinc_ga4_mcp.auth.scopes import (
    ANALYTICS_EDIT,
    ANALYTICS_READONLY,
    missing_scopes,
    required_scopes,
)
from taglinc_ga4_mcp.config import Capability


def test_read_groups_need_only_readonly() -> None:
    assert required_scopes({Capability.READ, Capability.ANALYZE}) == (ANALYTICS_READONLY,)


def test_write_groups_add_edit_scope() -> None:
    for group in (Capability.CREATE, Capability.UPDATE, Capability.DELETE):
        scopes = required_scopes({Capability.READ, group})
        assert ANALYTICS_EDIT in scopes
        assert ANALYTICS_READONLY in scopes


def test_edit_scope_covers_readonly() -> None:
    assert missing_scopes([ANALYTICS_EDIT], [ANALYTICS_READONLY]) == ()


def test_missing_scopes_reported() -> None:
    required = [ANALYTICS_READONLY, ANALYTICS_EDIT]
    assert missing_scopes([ANALYTICS_READONLY], required) == (ANALYTICS_EDIT,)
