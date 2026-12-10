"""Property health checks built from Admin API configuration and a small report.

These inspect configuration and reported data only. They do not observe what tags
fire on a live website.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from taglinc_ga4_mcp.api import Ga4ApiError, Ga4Client
from taglinc_ga4_mcp.models import DateRange, DiagnosticCheck, DiagnosticsOutput
from taglinc_ga4_mcp.services.reports import build_report_request, shape_report

UNASSIGNED_WARN_SHARE: Final = 0.10
CHANNEL_DIMENSION: Final = "sessionDefaultChannelGroup"


def _guard(name: str, fn: Callable[[], DiagnosticCheck]) -> DiagnosticCheck:
    try:
        return fn()
    except Ga4ApiError as exc:
        return DiagnosticCheck(
            check=name,
            status="error",
            finding=f"Could not run this check: {exc.message}",
            evidence={"error_kind": exc.kind},
            recommendation=exc.hint,
        )


def run_diagnostics(client: Ga4Client, property_name: str) -> DiagnosticsOutput:
    checks: list[DiagnosticCheck] = []
    prop: dict[str, Any] = {}

    def property_settings() -> DiagnosticCheck:
        prop.update(client.get_property(property_name))
        evidence = {
            "display_name": prop.get("display_name"),
            "time_zone": prop.get("time_zone"),
            "currency_code": prop.get("currency_code"),
            "industry_category": prop.get("industry_category"),
            "service_level": prop.get("service_level"),
        }
        missing = [k for k in ("time_zone", "currency_code") if not prop.get(k)]
        if missing:
            return DiagnosticCheck(
                check="property_settings",
                status="warning",
                finding=f"Property is missing: {', '.join(missing)}.",
                evidence=evidence,
                recommendation="Set the reporting time zone and currency in GA4 Admin → "
                "Property details.",
            )
        return DiagnosticCheck(
            check="property_settings",
            status="ok",
            finding="Time zone and currency are set.",
            evidence=evidence,
        )

    def retention() -> DiagnosticCheck:
        settings = client.get_data_retention_settings(property_name)
        value = str(settings.get("event_data_retention", ""))
        if value == "TWO_MONTHS":
            return DiagnosticCheck(
                check="data_retention",
                status="warning",
                finding="Event data retention is 2 months, which limits Explorations "
                "to recent data.",
                evidence={"event_data_retention": value},
                recommendation="Consider 14 months in Admin → Data collection → Data retention.",
            )
        return DiagnosticCheck(
            check="data_retention",
            status="ok",
            finding=f"Event data retention: {value or 'unknown'}.",
            evidence={"event_data_retention": value},
        )

    def streams() -> DiagnosticCheck:
        page = client.list_data_streams(property_name, max_items=50)
        kinds = [str(s.get("type_", "")) for s in page.items]
        if not page.items:
            return DiagnosticCheck(
                check="data_streams",
                status="warning",
                finding="No data streams. The property receives no data.",
                recommendation="Add a web or app data stream in GA4 Admin.",
            )
        return DiagnosticCheck(
            check="data_streams",
            status="ok",
            finding=f"{len(page.items)} data stream(s).",
            evidence={"stream_types": kinds},
        )

    def key_events() -> DiagnosticCheck:
        page = client.list_key_events(property_name, max_items=200)
        names = sorted(str(e.get("event_name", "")) for e in page.items)
        if not names:
            return DiagnosticCheck(
                check="key_events",
                status="warning",
                finding="No key events are defined, so conversion reporting is empty.",
                recommendation="Mark your important events (e.g. purchase, generate_lead) as "
                "key events in GA4 Admin → Events.",
            )
        return DiagnosticCheck(
            check="key_events",
            status="ok",
            finding=f"{len(names)} key event(s) defined.",
            evidence={"key_events": names[:50]},
        )

    def ads_links() -> DiagnosticCheck:
        page = client.list_google_ads_links(property_name, max_items=50)
        if not page.items:
            return DiagnosticCheck(
                check="google_ads_links",
                status="info",
                finding="No Google Ads account is linked.",
                recommendation="Link Google Ads in GA4 Admin if you advertise there, to import "
                "key events and see Ads cost data.",
            )
        return DiagnosticCheck(
            check="google_ads_links",
            status="ok",
            finding=f"{len(page.items)} Google Ads link(s).",
            evidence={"customer_ids": [link.get("customer_id") for link in page.items]},
        )

    def unassigned_traffic() -> DiagnosticCheck:
        request = build_report_request(
            property_name,
            metrics=["sessions"],
            dimensions=[CHANNEL_DIMENSION],
            date_ranges=[DateRange(start_date="28daysAgo", end_date="yesterday")],
        )
        result = client.run_report(request, max_rows=100)
        report = shape_report(
            result.response, property_name=property_name, request=request, result=result
        )
        total = sum(float(r["metrics"].get("sessions") or 0) for r in report.observed)
        unassigned = sum(
            float(r["metrics"].get("sessions") or 0)
            for r in report.observed
            if r["dimensions"].get(CHANNEL_DIMENSION) == "Unassigned"
        )
        evidence: dict[str, Any] = {
            "sessions_last_28_days": total,
            "unassigned_sessions": unassigned,
            "data_quality": report.data_quality.model_dump(),
        }
        if total == 0:
            return DiagnosticCheck(
                check="unassigned_traffic",
                status="warning",
                finding="No sessions in the last 28 days.",
                evidence=evidence,
                recommendation="Check that the GA4 tag is installed and firing on your site.",
            )
        share = unassigned / total
        evidence["unassigned_share"] = round(share, 4)
        if share > UNASSIGNED_WARN_SHARE:
            return DiagnosticCheck(
                check="unassigned_traffic",
                status="warning",
                finding=f"{share:.1%} of sessions are 'Unassigned' (last 28 days).",
                evidence=evidence,
                recommendation="Usually caused by missing or non-standard UTM parameters, or "
                "consent/tagging issues. Review UTM tagging and the GA4 tag setup.",
            )
        return DiagnosticCheck(
            check="unassigned_traffic",
            status="ok",
            finding=f"{share:.1%} of sessions are 'Unassigned' (last 28 days).",
            evidence=evidence,
        )

    for name, fn in (
        ("property_settings", property_settings),
        ("data_retention", retention),
        ("data_streams", streams),
        ("key_events", key_events),
        ("google_ads_links", ads_links),
        ("unassigned_traffic", unassigned_traffic),
    ):
        checks.append(_guard(name, fn))

    summary: dict[str, int] = {}
    for check in checks:
        summary[check.status] = summary.get(check.status, 0) + 1
    return DiagnosticsOutput(
        property=property_name,
        checks=checks,
        summary=summary,
        notes=[
            "These checks read GA4 configuration and reported data through the API. They do "
            "not test whether tags fire on your live website."
        ],
    )
