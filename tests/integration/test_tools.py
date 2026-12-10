"""Tool-level tests through a real in-process MCP client and a scripted GA4 backend."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import google.api_core.exceptions as gexc
import pytest
from google.analytics import admin_v1beta as admin
from google.analytics import data_v1beta as data
from mcp import Client

from taglinc_ga4_mcp.api import Ga4Client, RetryPolicy
from taglinc_ga4_mcp.config import load_settings
from taglinc_ga4_mcp.server import build_server
from tests.conftest import DEFAULT_TOOLS, READ_TOOLS


# ---- scripted fakes ---------------------------------------------------------------------
def response(
    dims: list[str],
    metrics: list[tuple[str, str]],
    rows: list[tuple[list[str], list[str]]],
    *,
    totals: list[tuple[list[str], list[str]]] | None = None,
    row_count: int | None = None,
    thresholded: bool = False,
) -> data.RunReportResponse:
    def row(values: tuple[list[str], list[str]]) -> data.Row:
        return data.Row(
            dimension_values=[data.DimensionValue(value=v) for v in values[0]],
            metric_values=[data.MetricValue(value=v) for v in values[1]],
        )

    return data.RunReportResponse(
        dimension_headers=[data.DimensionHeader(name=d) for d in dims],
        metric_headers=[
            data.MetricHeader(name=n, type_=getattr(data.MetricType, t)) for n, t in metrics
        ],
        rows=[row(r) for r in rows],
        totals=[row(t) for t in totals or []],
        row_count=len(rows) if row_count is None else row_count,
        metadata=data.ResponseMetaData(
            currency_code="EUR", time_zone="Europe/Berlin", subject_to_thresholding=thresholded
        ),
        property_quota=data.PropertyQuota(
            tokens_per_day=data.QuotaStatus(consumed=5, remaining=199_995)
        ),
    )


@dataclass
class ScriptedData:
    report: Callable[[dict[str, Any]], data.RunReportResponse] | None = None
    error: Exception | None = None
    requests: list[dict[str, Any]] = field(default_factory=list)

    def _record(self, request: dict[str, Any]) -> None:
        self.requests.append(request)
        if self.error is not None:
            raise self.error

    def run_report(self, request: dict[str, Any], **_: Any) -> data.RunReportResponse:
        self._record(request)
        assert self.report is not None
        return self.report(request)

    def run_realtime_report(
        self, request: dict[str, Any], **_: Any
    ) -> data.RunRealtimeReportResponse:
        self._record(request)
        return data.RunRealtimeReportResponse(
            dimension_headers=[data.DimensionHeader(name="country")],
            metric_headers=[
                data.MetricHeader(name="activeUsers", type_=data.MetricType.TYPE_INTEGER)
            ],
            rows=[
                data.Row(
                    dimension_values=[data.DimensionValue(value="Germany")],
                    metric_values=[data.MetricValue(value="7")],
                )
            ],
            row_count=1,
        )

    def get_metadata(self, request: dict[str, Any], **_: Any) -> data.Metadata:
        self._record(request)
        return data.Metadata(
            name=request["name"],
            dimensions=[
                data.DimensionMetadata(api_name="country", ui_name="Country"),
                data.DimensionMetadata(
                    api_name="customEvent:plan", ui_name="Plan", custom_definition=True
                ),
            ],
            metrics=[
                data.MetricMetadata(api_name="sessions", type_=data.MetricType.TYPE_INTEGER),
                data.MetricMetadata(api_name="engagementRate", type_=data.MetricType.TYPE_FLOAT),
            ],
        )

    def check_compatibility(
        self, request: dict[str, Any], **_: Any
    ) -> data.CheckCompatibilityResponse:
        self._record(request)
        ok, bad = data.Compatibility.COMPATIBLE, data.Compatibility.INCOMPATIBLE
        return data.CheckCompatibilityResponse(
            dimension_compatibilities=[
                data.DimensionCompatibility(
                    dimension_metadata=data.DimensionMetadata(api_name=n), compatibility=c
                )
                for n, c in (("country", ok), ("itemName", bad), ("city", ok))
            ],
            metric_compatibilities=[
                data.MetricCompatibility(
                    metric_metadata=data.MetricMetadata(api_name=n), compatibility=c
                )
                for n, c in (("sessions", ok), ("itemRevenue", bad))
            ],
        )


@dataclass
class ScriptedAdmin:
    lists: dict[str, list[Any]] = field(default_factory=dict)
    retention: str = "FOURTEEN_MONTHS"
    errors: dict[str, Exception] = field(default_factory=dict)
    requests: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def _list(self, method: str, attr: str, request: dict[str, Any]) -> Any:
        self.requests.append((method, request))
        if method in self.errors:
            raise self.errors[method]
        page = SimpleNamespace(**{attr: self.lists.get(method, []), "next_page_token": ""})
        return SimpleNamespace(pages=iter([page]))

    def list_account_summaries(self, request: dict[str, Any], **_: Any) -> Any:
        return self._list("list_account_summaries", "account_summaries", request)

    def list_data_streams(self, request: dict[str, Any], **_: Any) -> Any:
        return self._list("list_data_streams", "data_streams", request)

    def list_key_events(self, request: dict[str, Any], **_: Any) -> Any:
        return self._list("list_key_events", "key_events", request)

    def list_google_ads_links(self, request: dict[str, Any], **_: Any) -> Any:
        return self._list("list_google_ads_links", "google_ads_links", request)

    def list_custom_dimensions(self, request: dict[str, Any], **_: Any) -> Any:
        return self._list("list_custom_dimensions", "custom_dimensions", request)

    def list_custom_metrics(self, request: dict[str, Any], **_: Any) -> Any:
        return self._list("list_custom_metrics", "custom_metrics", request)

    def get_property(self, request: dict[str, Any], **_: Any) -> admin.Property:
        self.requests.append(("get_property", request))
        if "get_property" in self.errors:
            raise self.errors["get_property"]
        return admin.Property(
            name=request["name"],
            display_name="Shop",
            time_zone="Europe/Berlin",
            currency_code="EUR",
        )

    def get_data_retention_settings(
        self, request: dict[str, Any], **_: Any
    ) -> admin.DataRetentionSettings:
        self.requests.append(("get_data_retention_settings", request))
        return admin.DataRetentionSettings(
            name=request["name"],
            event_data_retention=getattr(
                admin.DataRetentionSettings.RetentionDuration, self.retention
            ),
        )


def make_server(
    *,
    data_fake: ScriptedData | None = None,
    admin_fake: ScriptedAdmin | None = None,
    env: dict[str, str] | None = None,
) -> Any:
    settings = load_settings(env or {})
    client = Ga4Client(
        lambda: None,  # type: ignore[arg-type,return-value]
        retry=RetryPolicy(max_attempts=2, sleep=lambda _: None),
        data_client=data_fake or ScriptedData(),
        admin_client=admin_fake or ScriptedAdmin(),
    )
    return build_server(settings, client=client)


async def call(server: Any, tool: str, args: dict[str, Any] | None = None) -> Any:
    async with Client(server) as client:
        return await client.call_tool(tool, args or {})


def error_of(result: Any) -> dict[str, Any]:
    assert result.is_error is True
    text = result.content[0].text
    # The SDK prefixes "Error executing tool <name>: "; our JSON payload follows it.
    assert text.startswith("Error executing tool ")
    error: dict[str, Any] = json.loads(text[text.index("{") :])["error"]
    return error


PROP = {"property_id": "123"}


# ---- registration ------------------------------------------------------------------------
async def test_capability_gating() -> None:
    async with Client(make_server(env={"TAGLINC_GA4_CAPABILITIES": "read"})) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == READ_TOOLS
    async with Client(make_server()) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == DEFAULT_TOOLS


# ---- read tools ---------------------------------------------------------------------------
async def test_list_accounts() -> None:
    fake = ScriptedAdmin(
        lists={
            "list_account_summaries": [
                admin.AccountSummary(
                    account="accounts/1",
                    display_name="Acme",
                    property_summaries=[
                        admin.PropertySummary(property="properties/123", display_name="Shop")
                    ],
                )
            ]
        }
    )
    result = await call(make_server(admin_fake=fake), "ga4_list_accounts")
    data_out = result.structured_content
    assert data_out["count"] == 1
    assert data_out["items"][0]["property_summaries"][0]["property"] == "properties/123"


async def test_property_required_without_default() -> None:
    error = error_of(await call(make_server(), "ga4_get_property"))
    assert error["kind"] == "invalid_argument"
    assert "TAGLINC_GA4_DEFAULT_PROPERTY" in error["hint"]


async def test_default_property_is_used() -> None:
    fake = ScriptedAdmin()
    server = make_server(admin_fake=fake, env={"TAGLINC_GA4_DEFAULT_PROPERTY": "999"})
    result = await call(server, "ga4_get_property")
    assert result.structured_content["item"]["name"] == "properties/999"


async def test_bad_property_id() -> None:
    error = error_of(await call(make_server(), "ga4_get_property", {"property_id": "abc"}))
    assert error["kind"] == "invalid_argument"


async def test_custom_definitions_and_lists() -> None:
    fake = ScriptedAdmin(
        lists={
            "list_custom_dimensions": [
                admin.CustomDimension(parameter_name="plan", display_name="Plan")
            ],
            "list_key_events": [admin.KeyEvent(event_name="purchase")],
        }
    )
    server = make_server(admin_fake=fake)
    defs = (await call(server, "ga4_list_custom_definitions", PROP)).structured_content
    assert defs["custom_dimensions"][0]["parameter_name"] == "plan"
    assert defs["custom_metrics"] == []
    events = (await call(server, "ga4_list_key_events", PROP)).structured_content
    assert events["items"][0]["event_name"] == "purchase"
    streams = (await call(server, "ga4_list_data_streams", PROP)).structured_content
    assert streams["count"] == 0
    links = (await call(server, "ga4_list_google_ads_links", PROP)).structured_content
    assert links["count"] == 0


async def test_get_metadata_search_and_custom_only() -> None:
    server = make_server()
    out = (await call(server, "ga4_get_metadata", {**PROP, "search": "RATE"})).structured_content
    assert [m["api_name"] for m in out["metrics"]] == ["engagementRate"]
    assert out["dimensions"] == []
    custom = (
        await call(server, "ga4_get_metadata", {**PROP, "custom_only": True})
    ).structured_content
    assert [d["api_name"] for d in custom["dimensions"]] == ["customEvent:plan"]
    assert custom["metrics"] == []
    only_dims = (
        await call(server, "ga4_get_metadata", {**PROP, "kind": "dimensions", "max_items": 1})
    ).structured_content
    assert only_dims["metrics"] == [] and only_dims["truncated"] is True


# ---- generic report ----------------------------------------------------------------------
async def test_run_report_request_and_output_shape() -> None:
    fake = ScriptedData(
        report=lambda req: response(
            ["country"],
            [("sessions", "TYPE_INTEGER"), ("engagementRate", "TYPE_FLOAT")],
            [(["Germany"], ["120", "0.61"]), (["France"], ["80", "0.5"])],
            totals=[([""], ["200", "0.57"])],
            row_count=40,
            thresholded=True,
        )
    )
    args = {
        **PROP,
        "metrics": ["sessions", "engagementRate"],
        "dimensions": ["country"],
        "dimension_filters": [{"field": "country", "value": "Spain", "exclude": True}],
        "order_by": [{"field": "sessions"}],
        "include_totals": True,
        "limit": 2,
    }
    result = await call(make_server(data_fake=fake), "ga4_run_report", args)
    assert result.is_error is False
    out = result.structured_content

    sent = fake.requests[0]
    assert sent["property"] == "properties/123"
    assert sent["limit"] == 2 and sent["offset"] == 0
    assert sent["metric_aggregations"] == ["TOTAL"]
    assert "not_expression" in sent["dimension_filter"]
    assert sent["return_property_quota"] is True

    assert out["observed"][0] == {
        "dimensions": {"country": "Germany"},
        "metrics": {"sessions": 120, "engagementRate": 0.61},
    }
    assert out["totals"][0]["metrics"]["sessions"] == 200
    assert out["metrics"] == [
        {"name": "sessions", "type": "TYPE_INTEGER"},
        {"name": "engagementRate", "type": "TYPE_FLOAT"},
    ]
    assert out["currency_code"] == "EUR" and out["time_zone"] == "Europe/Berlin"
    assert out["row_count"] == 40 and out["truncated"] is True and out["next_offset"] == 2
    assert out["data_quality"]["thresholded"] is True
    assert out["quota"]["tokens_per_day"]["remaining"] == 199_995


async def test_run_report_rejects_bad_metric_name_before_calling_ga4() -> None:
    fake = ScriptedData(report=lambda req: response([], [], []))
    result = await call(
        make_server(data_fake=fake), "ga4_run_report", {**PROP, "metrics": ["drop table"]}
    )
    assert error_of(result)["kind"] == "invalid_argument"
    assert fake.requests == []


async def test_api_errors_are_structured_and_not_retried_when_permanent() -> None:
    fake = ScriptedData(
        error=gexc.PermissionDenied(
            "Google Analytics Data API has not been used in project 42 before"
        )
    )
    result = await call(
        make_server(data_fake=fake), "ga4_run_report", {**PROP, "metrics": ["sessions"]}
    )
    error = error_of(result)
    assert error["kind"] == "api_disabled"
    assert error["retryable"] is False
    assert "Enable" in error["hint"]
    assert len(fake.requests) == 1


async def test_not_logged_in_gives_auth_error(tmp_path: Any) -> None:
    settings = load_settings({"TAGLINC_GA4_CONFIG_DIR": str(tmp_path)})
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("ga4_list_accounts", {})
    error = error_of(result)
    assert error["kind"] == "not_authenticated"
    assert "auth login" in error["hint"]


# ---- presets -------------------------------------------------------------------------------
OVERVIEW_METRICS = [
    ("totalUsers", "TYPE_INTEGER"),
    ("newUsers", "TYPE_INTEGER"),
    ("sessions", "TYPE_INTEGER"),
    ("engagedSessions", "TYPE_INTEGER"),
    ("engagementRate", "TYPE_FLOAT"),
    ("screenPageViews", "TYPE_INTEGER"),
]


async def test_overview_with_previous_period() -> None:
    fake = ScriptedData(
        report=lambda req: response(
            ["dateRange"],
            OVERVIEW_METRICS,
            [
                (["current"], ["100", "40", "150", "90", "0.6", "450"]),
                (["previous"], ["80", "30", "100", "50", "0.5", "300"]),
            ],
        )
    )
    out = (
        await call(make_server(data_fake=fake), "ga4_overview", {**PROP, "compare_previous": True})
    ).structured_content
    ranges = fake.requests[0]["date_ranges"]
    assert ranges == [
        {"start_date": "28daysAgo", "end_date": "yesterday", "name": "current"},
        {"start_date": "56daysAgo", "end_date": "29daysAgo", "name": "previous"},
    ]
    calc = {c["name"]: c for c in out["calculated"]}
    assert calc["pages_per_session"]["value"] == 3.0
    assert calc["pages_per_session"]["formula"] == "screenPageViews / sessions"
    assert calc["sessions_change"]["value"] == 50
    assert calc["sessions_change_pct"]["value"] == 50.0


async def test_overview_zero_sessions_is_not_invented() -> None:
    fake = ScriptedData(
        report=lambda req: response([], OVERVIEW_METRICS, [([], ["0", "0", "0", "0", "0", "0"])])
    )
    out = (await call(make_server(data_fake=fake), "ga4_overview", PROP)).structured_content
    pps = out["calculated"][0]
    assert pps["value"] is None
    assert "zero" in pps["note"]


async def test_compare_periods_iso_and_zero_previous() -> None:
    fake = ScriptedData(
        report=lambda req: response(
            ["dateRange"],
            [("keyEvents", "TYPE_INTEGER")],
            [(["current"], ["12"]), (["previous"], ["0"])],
        )
    )
    args = {
        **PROP,
        "metrics": ["keyEvents"],
        "current_range": {"start_date": "2026-03-01", "end_date": "2026-03-31"},
    }
    out = (await call(make_server(data_fake=fake), "ga4_compare_periods", args)).structured_content
    assert out["previous_range"] == {
        "start_date": "2026-01-29",
        "end_date": "2026-02-28",
        "name": "previous",
    }
    assert out["observed"] == {"current": {"keyEvents": 12.0}, "previous": {"keyEvents": 0.0}}
    pct = next(c for c in out["calculated"] if c["name"] == "keyEvents_change_pct")
    assert pct["value"] is None


async def test_compare_periods_mixed_dates_error() -> None:
    args = {
        **PROP,
        "metrics": ["sessions"],
        "current_range": {"start_date": "2026-01-01", "end_date": "today"},
    }
    error = error_of(await call(make_server(), "ga4_compare_periods", args))
    assert "explicitly" in error["message"]


@pytest.mark.parametrize(
    ("group_by", "dimension"),
    [("channel", "sessionDefaultChannelGroup"), ("campaign", "sessionCampaignName")],
)
async def test_traffic_acquisition(group_by: str, dimension: str) -> None:
    fake = ScriptedData(
        report=lambda req: response([dimension], [("sessions", "TYPE_INTEGER")], [])
    )
    out = (
        await call(
            make_server(data_fake=fake), "ga4_traffic_acquisition", {**PROP, "group_by": group_by}
        )
    ).structured_content
    assert fake.requests[0]["dimensions"] == [{"name": dimension}]
    assert any("attribution" in note for note in out["notes"])


async def test_key_event_report_filters_to_key_events() -> None:
    fake = ScriptedData(
        report=lambda req: response(["eventName"], [("keyEvents", "TYPE_INTEGER")], [])
    )
    await call(make_server(data_fake=fake), "ga4_key_event_report", PROP)
    sent = fake.requests[0]
    assert sent["metric_filter"]["filter"]["field_name"] == "keyEvents"


async def test_event_report_in_list_filter() -> None:
    fake = ScriptedData(
        report=lambda req: response(["eventName"], [("eventCount", "TYPE_INTEGER")], [])
    )
    await call(
        make_server(data_fake=fake),
        "ga4_event_report",
        {**PROP, "event_names": ["purchase", "sign_up"]},
    )
    in_list = fake.requests[0]["dimension_filter"]["filter"]["in_list_filter"]
    assert in_list["values"] == ["purchase", "sign_up"]


async def test_ecommerce_by_date_sorted_ascending() -> None:
    fake = ScriptedData(
        report=lambda req: response(["date"], [("purchaseRevenue", "TYPE_CURRENCY")], [])
    )
    out = (
        await call(
            make_server(data_fake=fake), "ga4_ecommerce_report", {**PROP, "group_by": "date"}
        )
    ).structured_content
    assert fake.requests[0]["order_bys"] == [
        {"dimension": {"dimension_name": "date"}, "desc": False}
    ]
    assert any("ecommerce events" in note for note in out["notes"])


async def test_landing_pages_request() -> None:
    fake = ScriptedData(
        report=lambda req: response(
            ["landingPagePlusQueryString"], [("sessions", "TYPE_INTEGER")], []
        )
    )
    await call(make_server(data_fake=fake), "ga4_landing_pages", {**PROP, "limit": 10})
    assert fake.requests[0]["dimensions"] == [{"name": "landingPagePlusQueryString"}]
    assert fake.requests[0]["limit"] == 10


async def test_realtime_report() -> None:
    fake = ScriptedData()
    out = (
        await call(
            make_server(data_fake=fake), "ga4_realtime_report", {**PROP, "dimensions": ["country"]}
        )
    ).structured_content
    assert fake.requests[0]["minute_ranges"] == [{"start_minutes_ago": 29, "end_minutes_ago": 0}]
    assert out["observed"][0]["metrics"]["activeUsers"] == 7
    bad = await call(
        make_server(), "ga4_realtime_report", {**PROP, "minutes_ago_start": 1, "minutes_ago_end": 5}
    )
    assert error_of(bad)["kind"] == "invalid_argument"


async def test_check_compatibility() -> None:
    fake = ScriptedData()
    result = await call(
        make_server(data_fake=fake),
        "ga4_check_compatibility",
        {**PROP, "metrics": ["sessions"], "dimensions": ["country"]},
    )
    assert result.is_error is False
    assert fake.requests[0]["dimensions"] == [{"name": "country"}]
    out = result.structured_content
    assert out["compatible"] is True
    assert out["requested"] == {"country": "COMPATIBLE", "sessions": "COMPATIBLE"}
    # Only the incompatible names come back, not GA4's full field catalogue.
    assert out["other_incompatible_dimensions"] == ["itemName"]
    assert out["other_incompatible_metrics"] == ["itemRevenue"]
    assert "city" not in str(out)


async def test_check_compatibility_flags_incompatible_and_unknown_fields() -> None:
    result = await call(
        make_server(data_fake=ScriptedData()),
        "ga4_check_compatibility",
        {**PROP, "metrics": ["sessions", "madeUpMetric"], "dimensions": ["itemName"]},
    )
    out = result.structured_content
    assert out["compatible"] is False
    assert out["incompatible_requested"] == ["itemName", "madeUpMetric"]
    assert out["requested"]["madeUpMetric"] == "UNKNOWN"
    assert out["other_incompatible_dimensions"] == []
    assert any("ga4_get_metadata" in n for n in out["notes"])


def test_compatibility_summary_caps_long_lists() -> None:
    from taglinc_ga4_mcp.tools.analyze import MAX_OTHER_INCOMPATIBLE, summarize_compatibility

    response = {
        "dimension_compatibilities": [
            {"dimension_metadata": {"api_name": f"d{i:03}"}, "compatibility": "INCOMPATIBLE"}
            for i in range(MAX_OTHER_INCOMPATIBLE + 10)
        ]
    }
    out = summarize_compatibility("properties/1", response, ["sessions"], [])
    assert len(out.other_incompatible_dimensions) == MAX_OTHER_INCOMPATIBLE
    assert any("truncated" in n for n in out.notes)


# ---- diagnostics -------------------------------------------------------------------------
async def test_diagnostics_flags_problems_and_survives_check_errors() -> None:
    admin_fake = ScriptedAdmin(
        retention="TWO_MONTHS",
        lists={"list_data_streams": [admin.DataStream(display_name="Web")]},
        errors={"list_google_ads_links": gexc.PermissionDenied("not allowed")},
    )
    data_fake = ScriptedData(
        report=lambda req: response(
            ["sessionDefaultChannelGroup"],
            [("sessions", "TYPE_INTEGER")],
            [(["Organic Search"], ["80"]), (["Unassigned"], ["20"])],
        )
    )
    out = (
        await call(
            make_server(admin_fake=admin_fake, data_fake=data_fake),
            "ga4_property_diagnostics",
            PROP,
        )
    ).structured_content
    by_check = {c["check"]: c for c in out["checks"]}
    assert by_check["property_settings"]["status"] == "ok"
    assert by_check["data_retention"]["status"] == "warning"
    assert by_check["data_streams"]["status"] == "ok"
    assert by_check["key_events"]["status"] == "warning"
    assert by_check["google_ads_links"]["status"] == "error"
    assert by_check["unassigned_traffic"]["status"] == "warning"
    assert by_check["unassigned_traffic"]["evidence"]["unassigned_share"] == 0.2
    assert out["summary"] == {"ok": 2, "warning": 3, "error": 1}
    assert "live website" in out["notes"][0]


async def test_diagnostics_no_traffic() -> None:
    data_fake = ScriptedData(
        report=lambda req: response(
            ["sessionDefaultChannelGroup"], [("sessions", "TYPE_INTEGER")], []
        )
    )
    out = (
        await call(make_server(data_fake=data_fake), "ga4_property_diagnostics", PROP)
    ).structured_content
    traffic = next(c for c in out["checks"] if c["check"] == "unassigned_traffic")
    assert traffic["status"] == "warning"
    assert "No sessions" in traffic["finding"]


async def test_numeric_property_id_is_accepted() -> None:
    """Some clients send 123456789 as a JSON number instead of a string."""
    fake = ScriptedData()
    result = await call(
        make_server(data_fake=fake),
        "ga4_check_compatibility",
        {"property_id": 7, "metrics": ["sessions"]},
    )
    assert result.is_error is False
    assert fake.requests[0]["property"] == "properties/7"


async def test_boolean_property_id_is_rejected() -> None:
    result = await call(
        make_server(data_fake=ScriptedData()),
        "ga4_check_compatibility",
        {"property_id": True, "metrics": ["sessions"]},
    )
    assert result.is_error is True


async def test_unknown_filter_key_is_rejected_not_ignored() -> None:
    """'negate' isn't a field (it's 'exclude'). Ignoring it would return the opposite rows."""
    fake = ScriptedData()
    result = await call(
        make_server(data_fake=fake),
        "ga4_run_report",
        {
            **PROP,
            "metrics": ["sessions"],
            "dimension_filters": [{"field": "country", "value": "Bangladesh", "negate": True}],
        },
    )
    assert result.is_error is True
    assert "negate" in result.content[0].text
    assert fake.requests == []
