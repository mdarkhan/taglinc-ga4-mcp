"""READ tools: discover accounts, properties and their configuration."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, BeforeValidator, Field

from taglinc_ga4_mcp.api import Page
from taglinc_ga4_mcp.models import ListOutput
from taglinc_ga4_mcp.tools._common import READ_ONLY, ToolContext, run_api


def _id_as_text(value: object) -> object:
    """Agents often send a numeric ID as a JSON number; accept it as text."""
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value


PropertyId = Annotated[
    str | None,
    BeforeValidator(_id_as_text),
    Field(
        default=None,
        description="GA4 property ID (123456789 or properties/123456789). "
        "Defaults to TAGLINC_GA4_DEFAULT_PROPERTY.",
    ),
]
MaxItems = Annotated[int, Field(default=200, ge=1, le=1000, description="Maximum items to return.")]
PageToken = Annotated[
    str | None, Field(default=None, description="next_page_token from a previous call.")
]


class ItemOutput(BaseModel):
    source: Literal["ga4"] = "ga4"
    item: dict[str, Any]


class CustomDefinitionsOutput(BaseModel):
    source: Literal["ga4"] = "ga4"
    property: str
    custom_dimensions: list[dict[str, Any]]
    custom_metrics: list[dict[str, Any]]


class MetadataOutput(BaseModel):
    source: Literal["ga4"] = "ga4"
    property: str
    dimensions: list[dict[str, Any]]
    metrics: list[dict[str, Any]]
    dimension_count: int
    metric_count: int
    truncated: bool


def _list(page: Page) -> ListOutput:
    return ListOutput(items=page.items, count=len(page.items), next_page_token=page.next_page_token)


def register_read_tools(server: MCPServer, ctx: ToolContext) -> None:
    client = ctx.client

    @server.tool(
        name="ga4_list_accounts",
        title="List GA4 accounts and properties",
        description="List the GA4 accounts the connected Google account can access, each with "
        "its properties (account summaries). Start here to find property IDs.",
        annotations=READ_ONLY,
    )
    async def ga4_list_accounts(
        max_items: MaxItems = 200, page_token: PageToken = None
    ) -> ListOutput:
        return _list(
            await run_api(client.list_account_summaries, max_items=max_items, page_token=page_token)
        )

    @server.tool(
        name="ga4_list_properties",
        title="List properties of a GA4 account",
        description="List the GA4 properties under one account, with time zone, currency and "
        "industry.",
        annotations=READ_ONLY,
    )
    async def ga4_list_properties(
        account_id: Annotated[str, Field(description="Account ID (123 or accounts/123).")],
        show_deleted: bool = False,
        max_items: MaxItems = 200,
        page_token: PageToken = None,
    ) -> ListOutput:
        return _list(
            await run_api(
                client.list_properties,
                account_id,
                show_deleted=show_deleted,
                max_items=max_items,
                page_token=page_token,
            )
        )

    @server.tool(
        name="ga4_get_property",
        title="Get GA4 property details",
        description="Get a property's settings: display name, time zone, currency, industry, "
        "service level and creation time.",
        annotations=READ_ONLY,
    )
    async def ga4_get_property(property_id: PropertyId = None) -> ItemOutput:
        name = ctx.property_name(property_id)
        return ItemOutput(item=await run_api(client.get_property, name))

    @server.tool(
        name="ga4_list_data_streams",
        title="List GA4 data streams",
        description="List a property's web/app data streams, including web measurement IDs.",
        annotations=READ_ONLY,
    )
    async def ga4_list_data_streams(
        property_id: PropertyId = None, max_items: MaxItems = 200
    ) -> ListOutput:
        name = ctx.property_name(property_id)
        return _list(await run_api(client.list_data_streams, name, max_items=max_items))

    @server.tool(
        name="ga4_list_custom_definitions",
        title="List GA4 custom dimensions and metrics",
        description="List a property's custom dimensions and custom metrics with their scope.",
        annotations=READ_ONLY,
    )
    async def ga4_list_custom_definitions(
        property_id: PropertyId = None, max_items: MaxItems = 200
    ) -> CustomDefinitionsOutput:
        name = ctx.property_name(property_id)
        dims = await run_api(client.list_custom_dimensions, name, max_items=max_items)
        mets = await run_api(client.list_custom_metrics, name, max_items=max_items)
        return CustomDefinitionsOutput(
            property=name, custom_dimensions=dims.items, custom_metrics=mets.items
        )

    @server.tool(
        name="ga4_list_key_events",
        title="List GA4 key events",
        description="List the events marked as key events (conversions) in a property.",
        annotations=READ_ONLY,
    )
    async def ga4_list_key_events(
        property_id: PropertyId = None, max_items: MaxItems = 200
    ) -> ListOutput:
        name = ctx.property_name(property_id)
        return _list(await run_api(client.list_key_events, name, max_items=max_items))

    @server.tool(
        name="ga4_list_google_ads_links",
        title="List GA4 ↔ Google Ads links",
        description="List the Google Ads accounts linked to a property.",
        annotations=READ_ONLY,
    )
    async def ga4_list_google_ads_links(
        property_id: PropertyId = None, max_items: MaxItems = 200
    ) -> ListOutput:
        name = ctx.property_name(property_id)
        return _list(await run_api(client.list_google_ads_links, name, max_items=max_items))

    @server.tool(
        name="ga4_get_metadata",
        title="Find GA4 dimensions and metrics",
        description="Look up the dimension and metric API names available for a property, "
        "including its custom definitions. Use 'search' to filter by API or UI name "
        "before building a report.",
        annotations=READ_ONLY,
    )
    async def ga4_get_metadata(
        property_id: PropertyId = None,
        search: Annotated[
            str | None, Field(default=None, description="Case-insensitive name filter.")
        ] = None,
        kind: Literal["all", "dimensions", "metrics"] = "all",
        custom_only: bool = False,
        max_items: MaxItems = 200,
    ) -> MetadataOutput:
        name = ctx.property_name(property_id)
        meta = await run_api(client.get_metadata, name)
        needle = (search or "").lower()

        def keep(item: dict[str, Any]) -> bool:
            if custom_only and not item.get("custom_definition"):
                return False
            text = f"{item.get('api_name', '')} {item.get('ui_name', '')}".lower()
            return needle in text

        def slim(item: dict[str, Any], metric: bool) -> dict[str, Any]:
            out = {
                "api_name": item.get("api_name"),
                "ui_name": item.get("ui_name"),
                "category": item.get("category"),
                "custom_definition": bool(item.get("custom_definition")),
            }
            if metric:
                out["type"] = item.get("type_")
            return out

        dims = (
            [slim(d, False) for d in meta.get("dimensions", []) if keep(d)]
            if kind != "metrics"
            else []
        )
        mets = (
            [slim(m, True) for m in meta.get("metrics", []) if keep(m)]
            if kind != "dimensions"
            else []
        )
        truncated = len(dims) > max_items or len(mets) > max_items
        return MetadataOutput(
            property=name,
            dimensions=dims[:max_items],
            metrics=mets[:max_items],
            dimension_count=len(dims),
            metric_count=len(mets),
            truncated=truncated,
        )
