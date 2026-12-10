from __future__ import annotations

import pytest
from pydantic import ValidationError

from taglinc_ga4_mcp.models import (
    DateRange,
    DimensionFilter,
    MetricFilter,
    OrderBy,
    and_group,
    previous_period,
    validate_api_name,
)
from taglinc_ga4_mcp.services.metrics import change_metrics, ratio_metric, safe_ratio
from taglinc_ga4_mcp.services.reports import (
    ReportInputError,
    build_report_request,
    data_quality,
    parse_number,
)


# ---- dates ------------------------------------------------------------------------
@pytest.mark.parametrize("value", ["today", "yesterday", "7daysAgo", "2026-02-28"])
def test_valid_dates(value: str) -> None:
    DateRange(start_date=value, end_date=value)


@pytest.mark.parametrize("value", ["2026-02-30", "last week", "7days", "26-01-01"])
def test_invalid_dates(value: str) -> None:
    with pytest.raises(ValidationError):
        DateRange(start_date=value, end_date="today")


@pytest.mark.parametrize(
    ("start", "end"), [("2026-03-02", "2026-03-01"), ("yesterday", "7daysAgo")]
)
def test_reversed_ranges_rejected(start: str, end: str) -> None:
    with pytest.raises(ValidationError, match="on or before"):
        DateRange(start_date=start, end_date=end)


def test_previous_period_iso() -> None:
    prev = previous_period(DateRange(start_date="2026-03-01", end_date="2026-03-31"))
    assert (prev.start_date, prev.end_date) == ("2026-01-29", "2026-02-28")


def test_previous_period_relative() -> None:
    prev = previous_period(DateRange(start_date="28daysAgo", end_date="yesterday"))
    assert (prev.start_date, prev.end_date) == ("56daysAgo", "29daysAgo")
    today = previous_period(DateRange(start_date="today", end_date="today"))
    assert (today.start_date, today.end_date) == ("1daysAgo", "1daysAgo")


def test_previous_period_mixed_needs_explicit_range() -> None:
    with pytest.raises(ValueError, match="explicitly"):
        previous_period(DateRange(start_date="2026-01-01", end_date="today"))


# ---- filters & names ----------------------------------------------------------------
@pytest.mark.parametrize("name", ["sessions", "customEvent:plan_type", "customUser:tier.x"])
def test_valid_api_names(name: str) -> None:
    assert validate_api_name(name) == name


@pytest.mark.parametrize("name", ["", "1abc", "drop table", "a;b", "x" * 101])
def test_invalid_api_names(name: str) -> None:
    with pytest.raises(ValueError):
        validate_api_name(name)


def test_dimension_filter_shapes() -> None:
    exact = DimensionFilter(field="country", value="Germany").to_api()
    assert exact["filter"]["string_filter"]["match_type"] == "EXACT"
    in_list = DimensionFilter(field="eventName", in_list=["a", "b"], exclude=True).to_api()
    assert in_list["not_expression"]["filter"]["in_list_filter"]["values"] == ["a", "b"]
    with pytest.raises(ValidationError):
        DimensionFilter(field="country")
    with pytest.raises(ValidationError):
        DimensionFilter(field="country", value="x", in_list=["y"])


def test_metric_filter_int_vs_double() -> None:
    as_int = MetricFilter(field="sessions", operation="GREATER_THAN", value=10).to_api()
    assert as_int["filter"]["numeric_filter"]["value"] == {"int64_value": 10}
    as_float = MetricFilter(field="engagementRate", operation="LESS_THAN", value=0.5).to_api()
    assert as_float["filter"]["numeric_filter"]["value"] == {"double_value": 0.5}


def test_order_by_and_group() -> None:
    assert OrderBy(field="date", kind="dimension", descending=False).to_api() == {
        "dimension": {"dimension_name": "date"},
        "desc": False,
    }
    assert and_group([]) is None
    assert and_group([{"a": 1}]) == {"a": 1}
    assert and_group([{"a": 1}, {"b": 2}]) == {"and_group": {"expressions": [{"a": 1}, {"b": 2}]}}


# ---- request building -----------------------------------------------------------------
def test_build_request_defaults_and_options() -> None:
    request = build_report_request(
        "properties/1",
        metrics=["sessions"],
        dimensions=["country"],
        dimension_filters=[DimensionFilter(field="country", value="DE")],
        metric_filters=[MetricFilter(field="sessions", operation="GREATER_THAN", value=1)],
        order_by=[OrderBy(field="sessions")],
        totals=True,
        currency_code="EUR",
    )
    assert request["date_ranges"] == [{"start_date": "28daysAgo", "end_date": "yesterday"}]
    assert request["metric_aggregations"] == ["TOTAL"]
    assert request["currency_code"] == "EUR"
    assert "dimension_filter" in request and "metric_filter" in request


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"metrics": []}, "1 to 10 metrics"),
        ({"metrics": [f"m{i}" for i in range(11)]}, "1 to 10 metrics"),
        ({"metrics": ["sessions"], "dimensions": [f"d{i}" for i in range(10)]}, "at most 9"),
        ({"metrics": ["sessions", "sessions"]}, "must not repeat"),
        (
            {
                "metrics": ["sessions"],
                "date_ranges": [DateRange(start_date="today", end_date="today")] * 5,
            },
            "4 date ranges",
        ),
    ],
)
def test_build_request_limits(kwargs: dict[str, object], match: str) -> None:
    with pytest.raises(ReportInputError, match=match):
        build_report_request("properties/1", **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw", "kind", "expected"),
    [
        ("12", "TYPE_INTEGER", 12),
        ("12", "TYPE_FLOAT", 12.0),
        ("0.25", "TYPE_FLOAT", 0.25),
        ("", "TYPE_INTEGER", None),
        (None, "TYPE_INTEGER", None),
        ("n/a", "TYPE_FLOAT", None),
    ],
)
def test_parse_number(raw: str | None, kind: str, expected: float | None) -> None:
    value = parse_number(raw, kind)
    assert value == expected
    assert type(value) is type(expected)


def test_data_quality_notes() -> None:
    quality = data_quality(
        {
            "metadata": {
                "subject_to_thresholding": True,
                "data_loss_from_other_row": True,
                "sampling_metadatas": [{"samples_read_count": 1, "sampling_space_size": 10}],
            }
        }
    )
    assert quality.thresholded and quality.sampled and quality.data_loss_from_other_row
    assert len(quality.notes) == 3
    assert data_quality({}).notes == []


# ---- metric math ------------------------------------------------------------------------
def test_safe_ratio() -> None:
    assert safe_ratio(1, 4) == 0.25
    assert safe_ratio(1, 0) is None
    assert safe_ratio(None, 4) is None


def test_ratio_metric_reports_formula_and_missing() -> None:
    ok = ratio_metric("pages_per_session", "screenPageViews", 300, "sessions", 100)
    assert ok.value == 3.0
    assert ok.formula == "screenPageViews / sessions"
    zero = ratio_metric("pages_per_session", "screenPageViews", 300, "sessions", 0)
    assert zero.value is None and zero.note and "zero" in zero.note
    missing = ratio_metric("x", "a", None, "b", 2)
    assert missing.value is None and missing.note and "a is missing" in missing.note


def test_change_metrics() -> None:
    absolute, pct = change_metrics("sessions", 150, 100)
    assert (absolute.value, pct.value) == (50, 50.0)
    _, from_zero = change_metrics("sessions", 10, 0)
    assert from_zero.value is None and from_zero.note and "zero" in from_zero.note
    gone, _ = change_metrics("sessions", None, 3)
    assert gone.value is None
