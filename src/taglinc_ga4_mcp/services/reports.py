"""Build GA4 report requests and shape responses into the TagLinc envelope."""

from __future__ import annotations

from typing import Any, Final

from taglinc_ga4_mcp.api.pagination import ReportResult
from taglinc_ga4_mcp.models import (
    MAX_DIMENSIONS,
    MAX_METRICS,
    DataQuality,
    DateRange,
    DimensionFilter,
    MetricFilter,
    OrderBy,
    ReportOutput,
    and_group,
    validate_api_name,
)

_INTEGER_TYPES: Final = frozenset({"TYPE_INTEGER"})


class ReportInputError(ValueError):
    """The requested report is invalid before reaching GA4."""


def build_report_request(
    property_name: str,
    *,
    metrics: list[str],
    dimensions: list[str] | None = None,
    date_ranges: list[DateRange] | None = None,
    dimension_filters: list[DimensionFilter] | None = None,
    metric_filters: list[MetricFilter] | None = None,
    order_by: list[OrderBy] | None = None,
    totals: bool = False,
    keep_empty_rows: bool = False,
    currency_code: str | None = None,
) -> dict[str, Any]:
    dims = list(dimensions or [])
    if not 1 <= len(metrics) <= MAX_METRICS:
        raise ReportInputError(f"Give 1 to {MAX_METRICS} metrics.")
    if len(dims) > MAX_DIMENSIONS:
        raise ReportInputError(f"Give at most {MAX_DIMENSIONS} dimensions.")
    for name in (*metrics, *dims):
        validate_api_name(name)
    if len(set(metrics)) != len(metrics) or len(set(dims)) != len(dims):
        raise ReportInputError("Metric and dimension names must not repeat.")
    ranges = date_ranges or [DateRange(start_date="28daysAgo", end_date="yesterday")]
    if len(ranges) > 4:
        raise ReportInputError("GA4 accepts at most 4 date ranges per report.")

    request: dict[str, Any] = {
        "property": property_name,
        "metrics": [{"name": m} for m in metrics],
        "dimensions": [{"name": d} for d in dims],
        "date_ranges": [r.to_api() for r in ranges],
        "keep_empty_rows": keep_empty_rows,
    }
    dim_filter = and_group([f.to_api() for f in dimension_filters or []])
    if dim_filter:
        request["dimension_filter"] = dim_filter
    metric_filter = and_group([f.to_api() for f in metric_filters or []])
    if metric_filter:
        request["metric_filter"] = metric_filter
    if order_by:
        request["order_bys"] = [o.to_api() for o in order_by]
    if totals:
        request["metric_aggregations"] = ["TOTAL"]
    if currency_code:
        request["currency_code"] = currency_code
    return request


def parse_number(raw: str | None, metric_type: str) -> float | int | None:
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if metric_type in _INTEGER_TYPES and value.is_integer():
        return int(value)
    return value


def _rows(
    raw_rows: list[dict[str, Any]], dimensions: list[str], metric_types: list[tuple[str, str]]
) -> list[dict[str, Any]]:
    shaped = []
    for row in raw_rows:
        dim_values = [v.get("value") for v in row.get("dimension_values", [])]
        met_values = [v.get("value") for v in row.get("metric_values", [])]
        shaped.append(
            {
                "dimensions": dict(zip(dimensions, dim_values, strict=False)),
                "metrics": {
                    name: parse_number(value, kind)
                    for (name, kind), value in zip(metric_types, met_values, strict=False)
                },
            }
        )
    return shaped


def data_quality(response: dict[str, Any]) -> DataQuality:
    meta = response.get("metadata") or {}
    sampling = list(meta.get("sampling_metadatas") or [])
    quality = DataQuality(
        sampled=bool(sampling),
        sampling=sampling,
        thresholded=bool(meta.get("subject_to_thresholding")),
        data_loss_from_other_row=bool(meta.get("data_loss_from_other_row")),
        empty_reason=meta.get("empty_reason") or None,
    )
    if quality.sampled:
        quality.notes.append("GA4 sampled this report; values are estimates.")
    if quality.thresholded:
        quality.notes.append("GA4 applied privacy thresholds; rows with few users may be missing.")
    if quality.data_loss_from_other_row:
        quality.notes.append("Some rows were grouped into '(other)' because of high cardinality.")
    return quality


def shape_report(
    response: dict[str, Any],
    *,
    property_name: str,
    request: dict[str, Any],
    result: ReportResult | None = None,
) -> ReportOutput:
    """Convert a GA4 response dict into :class:`ReportOutput`."""
    dimensions = [h.get("name", "") for h in response.get("dimension_headers", [])]
    metric_types = [
        (h.get("name", ""), str(h.get("type_", "") or ""))
        for h in response.get("metric_headers", [])
    ]
    rows = _rows(response.get("rows", []), dimensions, metric_types)
    totals = _rows(response.get("totals", []), dimensions, metric_types)
    meta = response.get("metadata") or {}
    row_count = int(response.get("row_count", 0) or 0)
    return ReportOutput(
        property=property_name,
        date_ranges=list(request.get("date_ranges", [])),
        time_zone=meta.get("time_zone") or None,
        currency_code=meta.get("currency_code") or None,
        dimensions=dimensions,
        metrics=[{"name": n, "type": t} for n, t in metric_types],
        observed=rows,
        totals=totals,
        row_count=result.row_count if result else row_count,
        rows_returned=len(rows),
        truncated=result.truncated if result else len(rows) < row_count,
        next_offset=result.next_offset if result else None,
        data_quality=data_quality(response),
        quota=response.get("property_quota") or None,
    )
