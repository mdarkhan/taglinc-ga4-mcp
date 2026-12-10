from __future__ import annotations

from mcp import Client

from taglinc_ga4_mcp import __version__
from taglinc_ga4_mcp.config import load_settings
from taglinc_ga4_mcp.server import build_server
from tests.conftest import DEFAULT_TOOLS


async def test_lists_server_info_tool_with_read_only_annotations() -> None:
    async with Client(build_server(load_settings({}))) as client:
        result = await client.list_tools()

    tools = {t.name: t for t in result.tools}
    assert set(tools) == DEFAULT_TOOLS
    for each in tools.values():
        assert each.annotations is not None
        assert each.annotations.read_only_hint is True, each.name
        assert each.output_schema is not None, each.name
    tool = tools["ga4_server_info"]
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is True
    assert tool.annotations.destructive_hint is False
    assert tool.output_schema is not None
    assert "enabled_capabilities" in tool.output_schema["properties"]


async def test_server_info_reports_settings() -> None:
    settings = load_settings(
        {
            "TAGLINC_GA4_CAPABILITIES": "read,analyze,update",
            "TAGLINC_GA4_DEMO": "1",
            "TAGLINC_GA4_DEFAULT_PROPERTY": "123",
            "TAGLINC_GA4_PROFILE": "agency",
        }
    )
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("ga4_server_info", {})

    assert result.is_error is False
    data = result.structured_content
    assert data is not None
    assert data["version"] == __version__
    assert data["enabled_capabilities"] == ["analyze", "read", "update"]
    assert data["writes_enabled"] is True
    assert data["demo_mode"] is True
    assert data["default_property"] == "properties/123"
    assert data["profile"] == "agency"
    assert data["auth_configured"] is False
    # Text fallback for clients that ignore structured content.
    assert result.content
    assert result.content[0].type == "text"


async def test_unknown_tool_is_an_error() -> None:
    async with Client(build_server(load_settings({}))) as client:
        result = await client.call_tool("ga4_does_not_exist", {})
    assert result.is_error is True
