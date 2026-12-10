"""OAuth scopes, requested per enabled capability group (least privilege)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from taglinc_ga4_mcp.config import Capability

ANALYTICS_READONLY: Final = "https://www.googleapis.com/auth/analytics.readonly"
ANALYTICS_EDIT: Final = "https://www.googleapis.com/auth/analytics.edit"

_WRITE_GROUPS: Final = frozenset({Capability.CREATE, Capability.UPDATE, Capability.DELETE})


def required_scopes(capabilities: Iterable[Capability]) -> tuple[str, ...]:
    """Scopes needed for the given capability groups.

    Reads and analysis need only ``analytics.readonly``. ``analytics.edit`` is
    requested only when a write group (create/update/delete) is enabled.
    """
    scopes = {ANALYTICS_READONLY}
    if _WRITE_GROUPS & set(capabilities):
        scopes.add(ANALYTICS_EDIT)
    return tuple(sorted(scopes))


def missing_scopes(granted: Iterable[str], required: Iterable[str]) -> tuple[str, ...]:
    """Required scopes not covered by the granted ones.

    ``analytics.edit`` also covers read access, so it satisfies ``analytics.readonly``.
    """
    have = set(granted)
    if ANALYTICS_EDIT in have:
        have.add(ANALYTICS_READONLY)
    return tuple(sorted(set(required) - have))
