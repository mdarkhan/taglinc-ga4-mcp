"""MCP server factory.

Tools are registered per capability group, so tools from a disabled group are never
visible to the client. In demo mode the same tools run against in-memory demo backends.
"""

from __future__ import annotations

import base64
import dataclasses
from functools import cache
from importlib import resources
from typing import Final

from google.auth.credentials import AnonymousCredentials
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.types import Icon, ToolAnnotations
from pydantic import BaseModel, Field

from taglinc_ga4_mcp import __version__
from taglinc_ga4_mcp.api import Ga4Client
from taglinc_ga4_mcp.auth import AuthManager, AuthStatus
from taglinc_ga4_mcp.config import Capability, Settings
from taglinc_ga4_mcp.demo import DEMO_PROPERTY, DemoAdmin, DemoData
from taglinc_ga4_mcp.safety import Approver, AuditLog, DialogApprover
from taglinc_ga4_mcp.tools._common import ToolContext
from taglinc_ga4_mcp.tools.analyze import register_analyze_tools
from taglinc_ga4_mcp.tools.read import register_read_tools
from taglinc_ga4_mcp.tools.write import register_write_tools

SERVER_NAME: Final = "taglinc-ga4-mcp"
WEBSITE: Final = "https://taglinc.com"


@cache
def server_icons() -> list[Icon]:
    """The TagLinc icon as a data URI, so clients can show it without any network request."""
    data = resources.files("taglinc_ga4_mcp").joinpath("assets/icon-64.png").read_bytes()
    src = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    return [Icon(src=src, mime_type="image/png", sizes=["64x64"])]


INSTRUCTIONS: Final = (
    "TagLinc GA4 MCP: tools for Google Analytics 4 properties the user has authorized. "
    "Tool outputs separate observed API values from calculated metrics; never invent "
    "missing values. Write tools, if enabled, return a preview first and need explicit "
    "user confirmation."
)
DEMO_INSTRUCTIONS: Final = (
    " DEMO MODE: all data is synthetic and writes only change in-memory demo state. "
    "Tell the user that results are demo data."
)

_READ_ONLY: Final = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


class ServerInfo(BaseModel):
    """Diagnostic information about this server instance (contains no secrets)."""

    name: str = Field(description="Server package name.")
    version: str = Field(description="Server version.")
    website: str = Field(description="Project website.")
    profile: str = Field(description="Credential profile name in use.")
    enabled_capabilities: list[str] = Field(description="Enabled tool capability groups.")
    writes_enabled: bool = Field(description="True if any create/update/delete group is enabled.")
    demo_mode: bool = Field(description="True if serving offline demo data.")
    default_property: str | None = Field(description="Default GA4 property, if configured.")
    auth_configured: bool = Field(description="True if a usable credential is stored.")
    auth: AuthStatus = Field(description="Non-secret credential status for the profile.")


def build_server(
    settings: Settings,
    auth: AuthManager | None = None,
    client: Ga4Client | None = None,
    oauth: tuple[AuthSettings, TokenVerifier] | None = None,
    approver: Approver | None = None,
) -> MCPServer:
    """Create the MCP server with tools for the enabled capability groups.

    The GA4 client is created lazily on first use, so the server starts (and lists tools)
    even before the user has logged in; data tools then return a clear auth error.
    """
    if settings.demo and not settings.default_property:
        settings = dataclasses.replace(settings, default_property=DEMO_PROPERTY)

    server: MCPServer = MCPServer(
        name=SERVER_NAME,
        title="TagLinc GA4",
        description="Open-source MCP server for Google Analytics 4 by TagLinc.",
        instructions=INSTRUCTIONS + (DEMO_INSTRUCTIONS if settings.demo else ""),
        website_url=WEBSITE,
        icons=server_icons(),
        version=__version__,
        log_level=settings.log_level,  # type: ignore[arg-type]
        auth=oauth[0] if oauth else None,
        token_verifier=oauth[1] if oauth else None,
    )

    manager = auth or AuthManager(settings)
    if settings.demo:
        # No Google account, no credential checks, nothing written to the real audit log.
        ctx = ToolContext(
            settings=settings,
            client=client
            or Ga4Client(AnonymousCredentials, admin_client=DemoAdmin(), data_client=DemoData()),
            approver=approver or DialogApprover(),
        )
    else:
        ctx = ToolContext(
            settings=settings,
            client=client or Ga4Client(manager.credentials),
            auth=manager,
            audit=AuditLog(settings.config_dir) if settings.writes_enabled else None,
            approver=approver or DialogApprover(),
        )
    if Capability.READ in settings.capabilities:
        _register_read_tools(server, settings, manager)
        register_read_tools(server, ctx)
    if Capability.ANALYZE in settings.capabilities:
        register_analyze_tools(server, ctx)
    if settings.writes_enabled:
        register_write_tools(server, ctx)

    return server


def _register_read_tools(server: MCPServer, settings: Settings, auth: AuthManager) -> None:
    @server.tool(
        name="ga4_server_info",
        title="TagLinc GA4 server info",
        description=(
            "Report this server's version, enabled capability groups, demo mode and whether "
            "credentials are configured. Use it to check the connection and setup."
        ),
        annotations=_READ_ONLY,
    )
    def ga4_server_info() -> ServerInfo:
        status = auth.status()  # reads the store on each call; never returns secrets
        return ServerInfo(
            name=SERVER_NAME,
            version=__version__,
            website=WEBSITE,
            profile=settings.profile,
            enabled_capabilities=sorted(c.value for c in settings.capabilities),
            writes_enabled=settings.writes_enabled,
            demo_mode=settings.demo,
            default_property=settings.default_property,
            auth_configured=status.state == "configured",
            auth=status,
        )
