"""Shared plumbing for tools: property resolution, threading and error reporting."""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final, TypeVar

import anyio.to_thread
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from taglinc_ga4_mcp.api import Ga4ApiError, Ga4Client
from taglinc_ga4_mcp.auth import AuthManager
from taglinc_ga4_mcp.config import ConfigError, Settings, normalize_property_id
from taglinc_ga4_mcp.safety import Approver, AuditLog, ConfirmationManager, DialogApprover

T = TypeVar("T")

READ_ONLY: Final = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,  # talks to Google Analytics
)


@dataclass
class ToolContext:
    settings: Settings
    client: Ga4Client
    auth: AuthManager | None = None
    confirm: ConfirmationManager = field(default_factory=ConfirmationManager)
    audit: AuditLog | None = None
    approver: Approver = field(default_factory=DialogApprover)

    def property_name(self, property_id: str | None) -> str:
        """Explicit property, else the configured default, else a clear error."""
        raw = property_id or self.settings.default_property
        if not raw:
            raise tool_error(
                Ga4ApiError(
                    "invalid_argument",
                    "No property_id given and no default property configured.",
                    hint="Pass property_id (find one with ga4_list_accounts) or set "
                    "TAGLINC_GA4_DEFAULT_PROPERTY in your MCP client config.",
                )
            )
        try:
            return normalize_property_id(raw)
        except ConfigError as exc:
            raise tool_error(Ga4ApiError("invalid_argument", str(exc))) from None


def tool_error(error: Ga4ApiError) -> ToolError:
    """A ToolError whose message is structured, secret-free JSON."""
    return ToolError(json.dumps({"error": error.to_info().model_dump()}))


def invalid(message: str) -> ToolError:
    return tool_error(Ga4ApiError("invalid_argument", message))


async def run_api(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run a blocking API call in a worker thread; map failures to ToolError."""
    try:
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
    except Ga4ApiError as exc:
        raise tool_error(exc) from None
