"""Tool input and output models shared by services and tools.

Outputs follow the TagLinc cross-platform envelope: ``observed`` values come straight
from the GA4 API, ``calculated`` values are derived here with their formula shown,
and ``data_quality`` surfaces sampling/thresholding so agents never over-trust data.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_DIMENSIONS: Final = 9
MAX_METRICS: Final = 10
_API_NAME_RE: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(:[A-Za-z0-9_.\-]+)?$")
_RELATIVE_RE: Final = re.compile(r"^(?:today|yesterday|(\d{1,4})daysAgo)$")
_ISO_RE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_api_name(name: str) -> str:
    """GA4 API field names, e.g. ``sessions`` or ``customEvent:plan_type``."""
    if not _API_NAME_RE.fullmatch(name) or len(name) > 100:
        raise ValueError(
            f"'{name}' is not a valid GA4 API field name (e.g. sessions, customEvent:plan)."
        )
    return name


def validate_date(value: str) -> str:
    value = value.strip()
    if _RELATIVE_RE.fullmatch(value):
        return value
    if _ISO_RE.fullmatch(value):
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"'{value}' is not a real calendar date.") from None
        return value
    raise ValueError(f"'{value}' must be YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo'.")


def _days_ago(value: str) -> int | None:
    if value == "today":
        return 0
    if value == "yesterday":
        return 1
    match = _RELATIVE_RE.fullmatch(value)
    return int(match.group(1)) if match and match.group(1) else None


# Agent input: an unknown key (e.g. "negate" instead of "exclude") must fail loudly. Ignoring
# it would silently return the opposite data.
STRICT_INPUT: Final = ConfigDict(extra="forbid")


class DateRange(BaseModel):
    model_config = STRICT_INPUT

    start_date: str = Field(description="YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo'.")
    end_date: str = Field(description="YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo'.")
    name: str | None = Field(default=None, description="Optional label, e.g. 'current'.")

    @field_validator("start_date", "end_date")
    @classmethod
    def _check(cls, value: str) -> str:
        return validate_date(value)

    @model_validator(mode="after")
    def _ordered(self) -> DateRange:
        if _ISO_RE.fullmatch(self.start_date) and _ISO_RE.fullmatch(self.end_date):
            if self.start_date > self.end_date:
                raise ValueError("start_date must be on or before end_date.")
        else:
            start, end = _days_ago(self.start_date), _days_ago(self.end_date)
            if start is not None and end is not None and start < end:
                raise ValueError("start_date must be on or before end_date.")
        return self

    def to_api(self) -> dict[str, str]:
        body = {"start_date": self.start_date, "end_date": self.end_date}
        if self.name:
            body["name"] = self.name
        return body


def previous_period(current: DateRange) -> DateRange:
    """Same-length period immediately before ``current``.

    Works for two ISO dates or two relative dates; mixed forms need an explicit range.
    """
    if _ISO_RE.fullmatch(current.start_date) and _ISO_RE.fullmatch(current.end_date):
        start = date.fromisoformat(current.start_date)
        end = date.fromisoformat(current.end_date)
        length = (end - start).days + 1
        prev_end = start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=length - 1)
        return DateRange(
            start_date=prev_start.isoformat(), end_date=prev_end.isoformat(), name="previous"
        )
    start_ago, end_ago = _days_ago(current.start_date), _days_ago(current.end_date)
    if start_ago is None or end_ago is None:
        raise ValueError(
            "Can't derive the previous period from mixed absolute/relative dates; "
            "pass previous_range explicitly."
        )
    length = start_ago - end_ago + 1
    return DateRange(
        start_date=f"{start_ago + length}daysAgo",
        end_date=f"{end_ago + length}daysAgo",
        name="previous",
    )


StringMatch = Literal[
    "EXACT", "BEGINS_WITH", "ENDS_WITH", "CONTAINS", "FULL_REGEXP", "PARTIAL_REGEXP"
]
NumericOp = Literal[
    "EQUAL", "LESS_THAN", "LESS_THAN_OR_EQUAL", "GREATER_THAN", "GREATER_THAN_OR_EQUAL"
]


class DimensionFilter(BaseModel):
    """Keep rows whose dimension matches. Several filters are combined with AND."""

    model_config = STRICT_INPUT

    field: str
    match_type: StringMatch = "EXACT"
    value: str | None = Field(default=None, description="Value to match (string filters).")
    in_list: list[str] | None = Field(default=None, description="Match any of these values.")
    case_sensitive: bool = False
    exclude: bool = Field(default=False, description="Invert the filter (NOT).")

    @field_validator("field")
    @classmethod
    def _name(cls, value: str) -> str:
        return validate_api_name(value)

    @model_validator(mode="after")
    def _one_of(self) -> DimensionFilter:
        if (self.value is None) == (self.in_list is None):
            raise ValueError("Give exactly one of 'value' or 'in_list'.")
        if self.in_list is not None and not 1 <= len(self.in_list) <= 100:
            raise ValueError("'in_list' must have 1 to 100 values.")
        return self

    def to_api(self) -> dict[str, Any]:
        if self.in_list is not None:
            inner: dict[str, Any] = {
                "field_name": self.field,
                "in_list_filter": {"values": self.in_list, "case_sensitive": self.case_sensitive},
            }
        else:
            inner = {
                "field_name": self.field,
                "string_filter": {
                    "match_type": self.match_type,
                    "value": self.value,
                    "case_sensitive": self.case_sensitive,
                },
            }
        expr: dict[str, Any] = {"filter": inner}
        return {"not_expression": expr} if self.exclude else expr


class MetricFilter(BaseModel):
    """Keep rows whose metric satisfies a numeric comparison (combined with AND)."""

    model_config = STRICT_INPUT

    field: str
    operation: NumericOp
    value: float

    @field_validator("field")
    @classmethod
    def _name(cls, value: str) -> str:
        return validate_api_name(value)

    def to_api(self) -> dict[str, Any]:
        number = (
            {"int64_value": int(self.value)}
            if float(self.value).is_integer()
            else {"double_value": self.value}
        )
        return {
            "filter": {
                "field_name": self.field,
                "numeric_filter": {"operation": self.operation, "value": number},
            }
        }


class OrderBy(BaseModel):
    model_config = STRICT_INPUT

    field: str
    kind: Literal["metric", "dimension"] = "metric"
    descending: bool = True

    @field_validator("field")
    @classmethod
    def _name(cls, value: str) -> str:
        return validate_api_name(value)

    def to_api(self) -> dict[str, Any]:
        key = (
            {"metric": {"metric_name": self.field}}
            if self.kind == "metric"
            else {"dimension": {"dimension_name": self.field}}
        )
        return {**key, "desc": self.descending}


def and_group(expressions: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not expressions:
        return None
    if len(expressions) == 1:
        return expressions[0]
    return {"and_group": {"expressions": expressions}}


# ---- outputs -------------------------------------------------------------------------
class CalculatedMetric(BaseModel):
    """A value derived by TagLinc, not returned by GA4. Always shows its formula."""

    name: str
    value: float | None
    formula: str
    inputs: dict[str, float | None] = Field(default_factory=dict)
    note: str | None = None


class DataQuality(BaseModel):
    sampled: bool = False
    sampling: list[dict[str, Any]] = Field(default_factory=list)
    thresholded: bool = Field(
        default=False, description="GA4 withheld some rows to protect user privacy."
    )
    data_loss_from_other_row: bool = Field(
        default=False, description="Some rows were grouped into '(other)' (high cardinality)."
    )
    empty_reason: str | None = None
    notes: list[str] = Field(default_factory=list)


class ReportOutput(BaseModel):
    source: Literal["ga4"] = "ga4"
    property: str
    date_ranges: list[dict[str, str]]
    time_zone: str | None = None
    currency_code: str | None = None
    dimensions: list[str]
    metrics: list[dict[str, str]] = Field(description="Metric names with their GA4 types.")
    observed: list[dict[str, Any]] = Field(
        description="Rows from GA4: {'dimensions': {...}, 'metrics': {...}}."
    )
    totals: list[dict[str, Any]] = Field(default_factory=list)
    calculated: list[CalculatedMetric] = Field(default_factory=list)
    row_count: int = Field(description="Total rows that match the query in GA4.")
    rows_returned: int
    truncated: bool
    next_offset: int | None = None
    data_quality: DataQuality = Field(default_factory=DataQuality)
    quota: dict[str, Any] | None = None
    notes: list[str] = Field(default_factory=list)


class ListOutput(BaseModel):
    source: Literal["ga4"] = "ga4"
    items: list[dict[str, Any]]
    count: int
    next_page_token: str | None = None


class WriteOutput(BaseModel):
    """Result of a write tool: a preview to confirm, an applied change, or no change."""

    source: Literal["ga4"] = "ga4"
    status: Literal["preview", "applied", "no_change"]
    action: str
    target: str
    changes: dict[str, Any] = Field(description="What will change / changed (before/after).")
    warnings: list[str] = Field(default_factory=list)
    irreversible: bool = False
    requires_acknowledgement: bool = Field(
        default=False, description="Apply only with acknowledge_risk=true."
    )
    confirmation_token: str | None = Field(
        default=None, description="Pass back unchanged, with identical parameters, to apply."
    )
    expires_at: str | None = None
    next_step: str | None = None
    result: dict[str, Any] | None = None
    audit_id: str | None = None
    human_confirmation: Literal["elicitation", "dialog", "agent_only"] | None = Field(
        default=None,
        description="How a person approved an applied change: the client's form "
        "(elicitation), TagLinc's native dialog, or agent_only (approval by the agent alone, "
        "chosen by the user with TAGLINC_GA4_WRITE_APPROVAL=agent).",
    )


class DiagnosticCheck(BaseModel):
    check: str
    status: Literal["ok", "warning", "info", "error"]
    finding: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    recommendation: str | None = None


class DiagnosticsOutput(BaseModel):
    source: Literal["ga4"] = "ga4"
    property: str
    checks: list[DiagnosticCheck]
    summary: dict[str, int]
    notes: list[str] = Field(default_factory=list)
