"""ANALYZE tools: reports, presets, comparisons and diagnostics (all read-only)."""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from taglinc_ga4_mcp.demo import DEMO_NOTE
from taglinc_ga4_mcp.models import (
    CalculatedMetric,
    DateRange,
    DiagnosticsOutput,
    DimensionFilter,
    MetricFilter,
    OrderBy,
    ReportOutput,
    previous_period,
    validate_api_name,
)
from taglinc_ga4_mcp.services.diagnostics import run_diagnostics
from taglinc_ga4_mcp.services.metrics import change_metrics, ratio_metric
from taglinc_ga4_mcp.services.reports import (
    ReportInputError,
    build_report_request,
    shape_report,
)
from taglinc_ga4_mcp.tools._common import READ_ONLY, ToolContext, invalid, run_api
from taglinc_ga4_mcp.tools.read import PropertyId

DateRangeArg = Annotated[
    DateRange | None,
    Field(default=None, description="Defaults to the last 28 complete days."),
]
Limit = Annotated[int, Field(default=50, ge=1, le=10_000, description="Maximum rows to return.")]

ACQUISITION_NOTE: Final = (
    "Session-scoped acquisition dimensions attribute each session to the source that started "
    "it. Key event counts here can differ from GA4 Advertising reports and from ad platforms "
    "(different attribution models and windows) — don't add them up across platforms."
)

CHANNEL: Final = "sessionDefaultChannelGroup"
ACQUISITION_DIMENSIONS: Final = {
    "channel": CHANNEL,
    "source_medium": "sessionSourceMedium",
    "source": "sessionSource",
    "medium": "sessionMedium",
    "campaign": "sessionCampaignName",
}


MAX_OTHER_INCOMPATIBLE: Final = 50


class CompatibilityOutput(BaseModel):
    """Compact answer: GA4 lists every field of the property, which is far too large to
    return as-is (around 175 KB on a typical property)."""

    source: Literal["ga4"] = "ga4"
    property: str
    compatible: bool = Field(description="True if all requested fields work together.")
    requested: dict[str, str] = Field(
        description="Each requested field and its compatibility (COMPATIBLE/INCOMPATIBLE)."
    )
    incompatible_requested: list[str]
    other_incompatible_dimensions: list[str] = Field(
        description="Other dimensions that can't be added to this request (names only)."
    )
    other_incompatible_metrics: list[str] = Field(
        description="Other metrics that can't be added to this request (names only)."
    )
    notes: list[str] = Field(default_factory=list)


def summarize_compatibility(
    property_name: str, response: dict[str, Any], metrics: list[str], dimensions: list[str]
) -> CompatibilityOutput:
    def table(key: str, meta: str) -> dict[str, str]:
        return {
            str(entry.get(meta, {}).get("api_name", "")): str(entry.get("compatibility", ""))
            for entry in response.get(key, [])
        }

    dims = table("dimension_compatibilities", "dimension_metadata")
    mets = table("metric_compatibilities", "metric_metadata")
    requested = {d: dims.get(d, "UNKNOWN") for d in dimensions}
    requested.update({m: mets.get(m, "UNKNOWN") for m in metrics})
    bad = sorted(f for f, c in requested.items() if c != "COMPATIBLE")
    other_dims = sorted(d for d, c in dims.items() if c == "INCOMPATIBLE" and d not in requested)
    other_mets = sorted(m for m, c in mets.items() if c == "INCOMPATIBLE" and m not in requested)
    notes = []
    if "UNKNOWN" in requested.values():
        notes.append(
            "UNKNOWN means GA4 didn't list the field: check its name with ga4_get_metadata."
        )
    if len(other_dims) > MAX_OTHER_INCOMPATIBLE or len(other_mets) > MAX_OTHER_INCOMPATIBLE:
        notes.append(f"Other incompatible fields truncated to {MAX_OTHER_INCOMPATIBLE} each.")
    return CompatibilityOutput(
        property=property_name,
        compatible=not bad,
        requested=requested,
        incompatible_requested=bad,
        other_incompatible_dimensions=other_dims[:MAX_OTHER_INCOMPATIBLE],
        other_incompatible_metrics=other_mets[:MAX_OTHER_INCOMPATIBLE],
        notes=notes,
    )


class ComparisonOutput(BaseModel):
    source: Literal["ga4"] = "ga4"
    property: str
    current_range: dict[str, str]
    previous_range: dict[str, str]
    observed: dict[str, dict[str, float | int | None]] = Field(
        description="Metric values per period, straight from GA4."
    )
    calculated: list[CalculatedMetric] = Field(
        description="Changes derived by TagLinc from the observed values, with formulas."
    )
    report: ReportOutput
    notes: list[str] = Field(default_factory=list)


def _value(report: ReportOutput, metric: str, range_name: str | None = None) -> float | None:
    """A metric from the totals/single row, optionally for one named date range."""
    rows = report.totals or report.observed
    for row in rows:
        if range_name is None or row["dimensions"].get("dateRange") == range_name:
            value = row["metrics"].get(metric)
            return None if value is None else float(value)
    return None


def register_analyze_tools(server: MCPServer, ctx: ToolContext) -> None:  # noqa: PLR0915
    client = ctx.client

    def build(name: str, **kwargs: Any) -> dict[str, Any]:
        try:
            return build_report_request(name, **kwargs)
        except (ReportInputError, ValueError) as exc:
            raise invalid(str(exc)) from None

    async def report(
        name: str, request: dict[str, Any], *, limit: int, offset: int = 0
    ) -> ReportOutput:
        body = {**request, "offset": offset, "limit": limit}
        result = await run_api(client.run_report, body, max_rows=limit)
        return demo_label(
            shape_report(result.response, property_name=name, request=request, result=result)
        )

    def demo_label(out: ReportOutput) -> ReportOutput:
        if ctx.settings.demo:
            out.notes.insert(0, DEMO_NOTE)
        return out

    def range_or_default(date_range: DateRange | None) -> DateRange:
        return date_range or DateRange(start_date="28daysAgo", end_date="yesterday")

    # ---- generic ---------------------------------------------------------------------
    @server.tool(
        name="ga4_run_report",
        title="Run a GA4 report",
        description="Run a custom GA4 Data API report with any dimensions and metrics "
        "(use ga4_get_metadata to find names). Supports filters, sorting, up to 4 date "
        "ranges, totals and paging with offset.",
        annotations=READ_ONLY,
    )
    async def ga4_run_report(
        metrics: Annotated[list[str], Field(min_length=1, max_length=10)],
        dimensions: Annotated[list[str] | None, Field(default=None, max_length=9)] = None,
        date_ranges: Annotated[
            list[DateRange] | None,
            Field(default=None, max_length=4, description="Defaults to the last 28 days."),
        ] = None,
        dimension_filters: list[DimensionFilter] | None = None,
        metric_filters: list[MetricFilter] | None = None,
        order_by: list[OrderBy] | None = None,
        limit: Limit = 100,
        offset: Annotated[int, Field(default=0, ge=0)] = 0,
        include_totals: bool = False,
        property_id: PropertyId = None,
    ) -> ReportOutput:
        name = ctx.property_name(property_id)
        request = build(
            name,
            metrics=metrics,
            dimensions=dimensions,
            date_ranges=date_ranges,
            dimension_filters=dimension_filters,
            metric_filters=metric_filters,
            order_by=order_by,
            totals=include_totals,
        )
        return await report(name, request, limit=limit, offset=offset)

    @server.tool(
        name="ga4_realtime_report",
        title="GA4 realtime report",
        description="Activity in the last 30 minutes (up to 60 for GA4 360), e.g. active "
        "users by country, page or event.",
        annotations=READ_ONLY,
    )
    async def ga4_realtime_report(
        metrics: Annotated[list[str], Field(min_length=1, max_length=10)] = ["activeUsers"],  # noqa: B006
        dimensions: Annotated[list[str] | None, Field(default=None, max_length=9)] = None,
        minutes_ago_start: Annotated[int, Field(default=29, ge=0, le=59)] = 29,
        minutes_ago_end: Annotated[int, Field(default=0, ge=0, le=59)] = 0,
        limit: Limit = 50,
        property_id: PropertyId = None,
    ) -> ReportOutput:
        name = ctx.property_name(property_id)
        if minutes_ago_start < minutes_ago_end:
            raise invalid("minutes_ago_start must be >= minutes_ago_end.")
        try:
            for field_name in (*metrics, *(dimensions or [])):
                validate_api_name(field_name)
        except ValueError as exc:
            raise invalid(str(exc)) from None
        request = {
            "property": name,
            "metrics": [{"name": m} for m in metrics],
            "dimensions": [{"name": d} for d in dimensions or []],
            "minute_ranges": [
                {"start_minutes_ago": minutes_ago_start, "end_minutes_ago": minutes_ago_end}
            ],
            "limit": limit,
        }
        response = await run_api(client.run_realtime_report, request)
        out = shape_report(response, property_name=name, request=request)
        out.notes.append(f"Realtime window: {minutes_ago_start} to {minutes_ago_end} minutes ago.")
        return demo_label(out)

    @server.tool(
        name="ga4_check_compatibility",
        title="Check GA4 dimension/metric compatibility",
        description="Check whether dimensions and metrics can be used together in one report "
        "before running it.",
        annotations=READ_ONLY,
    )
    async def ga4_check_compatibility(
        metrics: Annotated[list[str], Field(max_length=10)],
        dimensions: Annotated[list[str] | None, Field(default=None, max_length=9)] = None,
        property_id: PropertyId = None,
    ) -> CompatibilityOutput:
        name = ctx.property_name(property_id)
        request = {
            "property": name,
            "metrics": [{"name": m} for m in metrics],
            "dimensions": [{"name": d} for d in dimensions or []],
        }
        response = await run_api(client.check_compatibility, request)
        return summarize_compatibility(name, response, metrics, list(dimensions or []))

    # ---- presets ---------------------------------------------------------------------
    @server.tool(
        name="ga4_overview",
        title="GA4 traffic overview",
        description="Users, new users, sessions, engaged sessions, engagement rate and page "
        "views for a period, with pages per session, optionally compared with the previous "
        "period.",
        annotations=READ_ONLY,
    )
    async def ga4_overview(
        date_range: DateRangeArg = None,
        compare_previous: bool = False,
        property_id: PropertyId = None,
    ) -> ReportOutput:
        name = ctx.property_name(property_id)
        metrics = [
            "totalUsers",
            "newUsers",
            "sessions",
            "engagedSessions",
            "engagementRate",
            "screenPageViews",
        ]
        current = range_or_default(date_range).model_copy(update={"name": "current"})
        ranges = [current]
        if compare_previous:
            try:
                ranges.append(previous_period(current))
            except ValueError as exc:
                raise invalid(str(exc)) from None
        out = await report(name, build(name, metrics=metrics, date_ranges=ranges), limit=10)
        range_name = "current" if compare_previous else None
        out.calculated.append(
            ratio_metric(
                "pages_per_session",
                "screenPageViews",
                _value(out, "screenPageViews", range_name),
                "sessions",
                _value(out, "sessions", range_name),
            )
        )
        if compare_previous:
            for metric in metrics:
                out.calculated.extend(
                    change_metrics(
                        metric, _value(out, metric, "current"), _value(out, metric, "previous")
                    )
                )
        return out

    @server.tool(
        name="ga4_landing_pages",
        title="GA4 landing pages",
        description="Top landing pages by sessions, with users, engagement rate, key events "
        "and revenue.",
        annotations=READ_ONLY,
    )
    async def ga4_landing_pages(
        date_range: DateRangeArg = None, limit: Limit = 50, property_id: PropertyId = None
    ) -> ReportOutput:
        name = ctx.property_name(property_id)
        request = build(
            name,
            metrics=["sessions", "totalUsers", "engagementRate", "keyEvents", "totalRevenue"],
            dimensions=["landingPagePlusQueryString"],
            date_ranges=[range_or_default(date_range)],
            order_by=[OrderBy(field="sessions")],
            totals=True,
        )
        return await report(name, request, limit=limit)

    @server.tool(
        name="ga4_traffic_acquisition",
        title="GA4 traffic acquisition",
        description="Sessions, users, engagement, key events and revenue by default channel "
        "group, source/medium, source, medium or campaign.",
        annotations=READ_ONLY,
    )
    async def ga4_traffic_acquisition(
        group_by: Literal["channel", "source_medium", "source", "medium", "campaign"] = "channel",
        date_range: DateRangeArg = None,
        limit: Limit = 50,
        property_id: PropertyId = None,
    ) -> ReportOutput:
        name = ctx.property_name(property_id)
        request = build(
            name,
            metrics=[
                "sessions",
                "totalUsers",
                "engagedSessions",
                "engagementRate",
                "keyEvents",
                "totalRevenue",
            ],
            dimensions=[ACQUISITION_DIMENSIONS[group_by]],
            date_ranges=[range_or_default(date_range)],
            order_by=[OrderBy(field="sessions")],
            totals=True,
        )
        out = await report(name, request, limit=limit)
        out.notes.append(ACQUISITION_NOTE)
        return out

    @server.tool(
        name="ga4_event_report",
        title="GA4 events",
        description="Event counts, users and events per user by event name, optionally "
        "limited to specific events.",
        annotations=READ_ONLY,
    )
    async def ga4_event_report(
        event_names: Annotated[
            list[str] | None, Field(default=None, max_length=100, description="Only these events.")
        ] = None,
        date_range: DateRangeArg = None,
        limit: Limit = 100,
        property_id: PropertyId = None,
    ) -> ReportOutput:
        name = ctx.property_name(property_id)
        filters = (
            [DimensionFilter(field="eventName", in_list=event_names, case_sensitive=True)]
            if event_names
            else None
        )
        request = build(
            name,
            metrics=["eventCount", "totalUsers", "eventCountPerUser"],
            dimensions=["eventName"],
            date_ranges=[range_or_default(date_range)],
            dimension_filters=filters,
            order_by=[OrderBy(field="eventCount")],
            totals=True,
        )
        return await report(name, request, limit=limit)

    @server.tool(
        name="ga4_key_event_report",
        title="GA4 key events (conversions)",
        description="Key event counts by event name, or key events and session key event rate "
        "by channel or source/medium.",
        annotations=READ_ONLY,
    )
    async def ga4_key_event_report(
        group_by: Literal["event", "channel", "source_medium"] = "event",
        date_range: DateRangeArg = None,
        limit: Limit = 50,
        property_id: PropertyId = None,
    ) -> ReportOutput:
        name = ctx.property_name(property_id)
        if group_by == "event":
            metrics, dims = ["keyEvents", "totalUsers"], ["eventName"]
            filters = [MetricFilter(field="keyEvents", operation="GREATER_THAN", value=0)]
        else:
            metrics = ["sessions", "keyEvents", "sessionKeyEventRate", "totalRevenue"]
            dims = [ACQUISITION_DIMENSIONS[group_by]]
            filters = []
        request = build(
            name,
            metrics=metrics,
            dimensions=dims,
            date_ranges=[range_or_default(date_range)],
            metric_filters=filters or None,
            order_by=[OrderBy(field="keyEvents")],
            totals=True,
        )
        out = await report(name, request, limit=limit)
        if group_by != "event":
            out.notes.append(ACQUISITION_NOTE)
        return out

    @server.tool(
        name="ga4_ecommerce_report",
        title="GA4 ecommerce and revenue",
        description="Purchase revenue, purchases, average purchase revenue and purchasers. "
        "Totals, or by item, channel or date. Values use the property currency.",
        annotations=READ_ONLY,
    )
    async def ga4_ecommerce_report(
        group_by: Literal["none", "item", "channel", "date"] = "none",
        date_range: DateRangeArg = None,
        limit: Limit = 50,
        property_id: PropertyId = None,
    ) -> ReportOutput:
        name = ctx.property_name(property_id)
        presets: dict[str, tuple[list[str], list[str], str]] = {
            "none": (
                [
                    "purchaseRevenue",
                    "ecommercePurchases",
                    "averagePurchaseRevenue",
                    "totalPurchasers",
                ],
                [],
                "purchaseRevenue",
            ),
            "item": (["itemRevenue", "itemsPurchased", "itemsViewed"], ["itemName"], "itemRevenue"),
            "channel": (
                ["purchaseRevenue", "ecommercePurchases", "sessions"],
                [CHANNEL],
                "purchaseRevenue",
            ),
            "date": (["purchaseRevenue", "ecommercePurchases"], ["date"], "date"),
        }
        metrics, dims, order_field = presets[group_by]
        order = (
            OrderBy(field="date", kind="dimension", descending=False)
            if group_by == "date"
            else OrderBy(field=order_field)
        )
        request = build(
            name,
            metrics=metrics,
            dimensions=dims,
            date_ranges=[range_or_default(date_range)],
            order_by=[order],
            totals=bool(dims),
        )
        out = await report(name, request, limit=limit)
        out.notes.append(
            "Ecommerce metrics require GA4 ecommerce events (e.g. purchase with value, "
            "currency and items). Zero values may mean they are not implemented."
        )
        return out

    @server.tool(
        name="ga4_compare_periods",
        title="Compare two GA4 periods",
        description="Compare metric totals between a period and the previous period (or a "
        "period you choose), with absolute and percentage change.",
        annotations=READ_ONLY,
    )
    async def ga4_compare_periods(
        metrics: Annotated[list[str], Field(min_length=1, max_length=10)],
        current_range: DateRangeArg = None,
        previous_range: Annotated[
            DateRange | None,
            Field(default=None, description="Defaults to the same-length period before."),
        ] = None,
        property_id: PropertyId = None,
    ) -> ComparisonOutput:
        name = ctx.property_name(property_id)
        current = range_or_default(current_range).model_copy(update={"name": "current"})
        try:
            previous = (previous_range or previous_period(current)).model_copy(
                update={"name": "previous"}
            )
        except ValueError as exc:
            raise invalid(str(exc)) from None
        out = await report(
            name, build(name, metrics=metrics, date_ranges=[current, previous]), limit=10
        )
        observed: dict[str, dict[str, float | int | None]] = {"current": {}, "previous": {}}
        calculated: list[CalculatedMetric] = []
        for metric in metrics:
            cur, prev = _value(out, metric, "current"), _value(out, metric, "previous")
            observed["current"][metric] = cur
            observed["previous"][metric] = prev
            calculated.extend(change_metrics(metric, cur, prev))
        return ComparisonOutput(
            property=name,
            current_range=current.to_api(),
            previous_range=previous.to_api(),
            observed=observed,
            calculated=calculated,
            report=out,
            notes=([DEMO_NOTE] if ctx.settings.demo else [])
            + ["Percentage change is null when the previous value is zero."],
        )

    @server.tool(
        name="ga4_property_diagnostics",
        title="GA4 property health check",
        description="Check a property's setup: time zone/currency, data retention, data "
        "streams, key events, Google Ads links and the share of 'Unassigned' traffic. "
        "Reads configuration and reported data only; it does not test live tags.",
        annotations=READ_ONLY,
    )
    async def ga4_property_diagnostics(property_id: PropertyId = None) -> DiagnosticsOutput:
        name = ctx.property_name(property_id)
        out = await run_api(run_diagnostics, client, name)
        if ctx.settings.demo:
            out.notes.insert(0, DEMO_NOTE)
        return out
