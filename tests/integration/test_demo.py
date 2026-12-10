"""Demo mode: every tool works offline, data is consistent, nothing touches Google."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters

from taglinc_ga4_mcp.cli import EXIT_OK, main
from taglinc_ga4_mcp.config import load_settings
from taglinc_ga4_mcp.demo import DEMO_NOTE, DEMO_PROPERTY
from taglinc_ga4_mcp.server import build_server
from tests.conftest import ANALYZE_TOOLS, READ_TOOLS
from tests.integration.test_tools import error_of

ALL = "read,analyze,create,update,delete"
CHANNEL = "sessionDefaultChannelGroup"

# Minimal arguments for each read/analyze tool; property defaults to the demo property.
TOOL_ARGS: dict[str, dict[str, Any]] = {
    "ga4_list_properties": {"account_id": "100000"},
    "ga4_run_report": {"metrics": ["sessions"], "dimensions": ["country"]},
    "ga4_check_compatibility": {"metrics": ["sessions"], "dimensions": ["country"]},
    "ga4_compare_periods": {"metrics": ["sessions", "keyEvents"]},
}


def demo_server(tmp_path: Path, caps: str = "read,analyze") -> Any:
    return build_server(
        load_settings(
            {
                "TAGLINC_GA4_DEMO": "1",
                "TAGLINC_GA4_CAPABILITIES": caps,
                "TAGLINC_GA4_CONFIG_DIR": str(tmp_path),
            }
        )
    )


async def call(server: Any, tool: str, args: dict[str, Any] | None = None) -> Any:
    async with Client(server) as client:
        return await client.call_tool(tool, args or {})


@pytest.mark.parametrize("tool", sorted(READ_TOOLS | ANALYZE_TOOLS))
async def test_every_read_and_analyze_tool_works_offline(tmp_path: Path, tool: str) -> None:
    result = await call(demo_server(tmp_path), tool, TOOL_ARGS.get(tool, {}))
    assert result.is_error is False, result.content
    data = result.structured_content
    if tool in ANALYZE_TOOLS and tool != "ga4_check_compatibility":
        assert data["notes"][0] == DEMO_NOTE


async def test_server_info_reports_demo(tmp_path: Path) -> None:
    data = (await call(demo_server(tmp_path), "ga4_server_info")).structured_content
    assert data["demo_mode"] is True
    assert data["default_property"] == DEMO_PROPERTY


async def test_rows_add_up_and_are_consistent(tmp_path: Path) -> None:
    out = (
        await call(demo_server(tmp_path), "ga4_traffic_acquisition", {"limit": 50})
    ).structured_content
    rows = out["observed"]
    assert len(rows) == out["row_count"] == 8
    total = out["totals"][0]["metrics"]
    assert abs(sum(r["metrics"]["sessions"] for r in rows) - total["sessions"]) <= len(rows)
    for row in rows:
        m = row["metrics"]
        assert 0 <= m["engagedSessions"] <= m["sessions"]
        assert 0 <= m["engagementRate"] <= 1
    unassigned = next(r for r in rows if r["dimensions"][CHANNEL] == "Unassigned")
    assert unassigned["metrics"]["sessions"] < 0.1 * total["sessions"]


async def test_previous_period_differs_and_is_deterministic(tmp_path: Path) -> None:
    server = demo_server(tmp_path)
    args = {"metrics": ["sessions"]}
    first = (await call(server, "ga4_compare_periods", args)).structured_content
    second = (await call(server, "ga4_compare_periods", args)).structured_content
    assert first["observed"] == second["observed"]
    assert first["observed"]["current"]["sessions"] != first["observed"]["previous"]["sessions"]
    pct = next(c for c in first["calculated"] if c["name"] == "sessions_change_pct")
    assert pct["value"] is not None and abs(pct["value"]) < 25  # plausible, not a fixed factor


OCTOBER = {"start_date": "2026-10-01", "end_date": "2026-10-31"}
NOVEMBER = {"start_date": "2026-11-01", "end_date": "2026-11-30"}


async def test_same_dates_give_same_numbers_in_every_tool_and_position(tmp_path: Path) -> None:
    """Regression: a date range's position in the request used to scale its numbers by 0.9,
    so October differed between ga4_overview and ga4_compare_periods (found in Claude
    Desktop testing)."""
    server = demo_server(tmp_path)
    overview = (await call(server, "ga4_overview", {"date_range": OCTOBER})).structured_content
    as_previous = (
        await call(
            server,
            "ga4_compare_periods",
            {"metrics": ["sessions"], "current_range": NOVEMBER, "previous_range": OCTOBER},
        )
    ).structured_content
    as_current = (
        await call(
            server,
            "ga4_compare_periods",
            {"metrics": ["sessions"], "current_range": OCTOBER, "previous_range": NOVEMBER},
        )
    ).structured_content
    daily = (
        await call(
            server,
            "ga4_run_report",
            {
                "metrics": ["sessions"],
                "dimensions": ["date"],
                "date_ranges": [OCTOBER],
                "include_totals": True,
                "limit": 100,
            },
        )
    ).structured_content

    october = overview["observed"][0]["metrics"]["sessions"]
    assert as_previous["observed"]["previous"]["sessions"] == october
    assert as_current["observed"]["current"]["sessions"] == october
    assert (
        as_previous["observed"]["current"]["sessions"]
        == as_current["observed"]["previous"]["sessions"]
    )
    assert sum(r["metrics"]["sessions"] for r in daily["observed"]) == october
    assert daily["totals"][0]["metrics"]["sessions"] == october


async def test_filters_ordering_and_paging(tmp_path: Path) -> None:
    server = demo_server(tmp_path)
    only_de = (
        await call(
            server,
            "ga4_run_report",
            {
                "metrics": ["sessions"],
                "dimensions": ["country"],
                "dimension_filters": [{"field": "country", "value": "germany"}],
            },
        )
    ).structured_content
    assert [r["dimensions"]["country"] for r in only_de["observed"]] == ["Germany"]

    ascending = (
        await call(
            server,
            "ga4_run_report",
            {
                "metrics": ["sessions"],
                "dimensions": ["deviceCategory"],
                "order_by": [{"field": "sessions", "descending": False}],
            },
        )
    ).structured_content
    values = [r["metrics"]["sessions"] for r in ascending["observed"]]
    assert values == sorted(values)

    page = (
        await call(
            server,
            "ga4_run_report",
            {"metrics": ["sessions"], "dimensions": ["date"], "limit": 10, "offset": 10},
        )
    ).structured_content
    assert page["row_count"] == 28
    assert page["rows_returned"] == 10
    assert page["truncated"] is True and page["next_offset"] == 20

    big_only = (
        await call(
            server,
            "ga4_run_report",
            {
                "metrics": ["sessions"],
                "dimensions": [CHANNEL],
                "metric_filters": [
                    {"field": "sessions", "operation": "GREATER_THAN", "value": 5000}
                ],
            },
        )
    ).structured_content
    assert all(r["metrics"]["sessions"] > 5000 for r in big_only["observed"])
    assert 0 < big_only["row_count"] < 8


async def test_key_events_and_ecommerce(tmp_path: Path) -> None:
    server = demo_server(tmp_path)
    key = (await call(server, "ga4_key_event_report")).structured_content
    names = {r["dimensions"]["eventName"] for r in key["observed"]}
    assert names == {"purchase", "generate_lead"}
    shop = (await call(server, "ga4_ecommerce_report")).structured_content
    m = shop["observed"][0]["metrics"]
    assert m["purchaseRevenue"] == pytest.approx(m["ecommercePurchases"] * 58.4, rel=1e-6)


async def test_ga4_style_errors(tmp_path: Path) -> None:
    server = demo_server(tmp_path)
    bad_metric = await call(server, "ga4_run_report", {"metrics": ["notAMetric"]})
    assert error_of(bad_metric)["kind"] == "invalid_argument"
    other_property = await call(server, "ga4_get_property", {"property_id": "999"})
    assert error_of(other_property)["kind"] == "not_found"


async def test_demo_writes_stay_in_memory(tmp_path: Path) -> None:
    server = demo_server(tmp_path, caps=ALL)
    args = {"parameter_name": "coupon_code", "display_name": "Coupon code"}
    async with Client(server) as client:
        preview = (await client.call_tool("ga4_create_custom_dimension", args)).structured_content
        assert preview["warnings"][0].startswith("DEMO MODE")
        applied = (
            await client.call_tool(
                "ga4_create_custom_dimension",
                {**args, "confirmation_token": preview["confirmation_token"]},
            )
        ).structured_content
        assert applied["status"] == "applied"
        listed = (await client.call_tool("ga4_list_custom_definitions")).structured_content
    names = [d["parameter_name"] for d in listed["custom_dimensions"]]
    assert "coupon_code" in names
    assert not (tmp_path / "audit.log").exists()


async def test_demo_retention_flow(tmp_path: Path) -> None:
    server = demo_server(tmp_path, caps=ALL)
    args = {"event_data_retention": "TWO_MONTHS"}
    async with Client(server) as client:
        preview = (await client.call_tool("ga4_update_data_retention", args)).structured_content
        assert preview["requires_acknowledgement"] is True
        applied = (
            await client.call_tool(
                "ga4_update_data_retention",
                {
                    **args,
                    "confirmation_token": preview["confirmation_token"],
                    "acknowledge_risk": True,
                },
            )
        ).structured_content
        assert applied["result"]["event_data_retention"] == "TWO_MONTHS"
        again = (await client.call_tool("ga4_update_data_retention", args)).structured_content
    assert again["status"] == "no_change"


def test_cli_demo_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--demo", "doctor"]) == EXIT_OK
    assert "demo mode     on" in capsys.readouterr().out


async def test_demo_over_real_stdio(tmp_path: Path) -> None:
    env = dict(os.environ, TAGLINC_GA4_CONFIG_DIR=str(tmp_path))
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "taglinc_ga4_mcp", "--demo"], env=env
    )
    async with Client(params, read_timeout_seconds=30) as client:
        result = await client.call_tool("ga4_overview", {})
    assert result.is_error is False
    assert result.structured_content["notes"][0] == DEMO_NOTE
    assert result.structured_content["observed"][0]["metrics"]["sessions"] > 0
