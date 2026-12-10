"""Mocked integration tests for the GA4 API layer.

Fake transports return *real* proto messages from the official client libraries and
honour page_size/page_token and offset/limit the way the GA4 APIs do.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import google.api_core.exceptions as gexc
import google.auth.exceptions as auth_exc
import pytest
from google.analytics import admin_v1beta as admin
from google.analytics import data_v1beta as data
from google.auth.credentials import AnonymousCredentials

from taglinc_ga4_mcp.api import Ga4ApiError, Ga4Client, RetryPolicy, call_with_retry, map_exception
from taglinc_ga4_mcp.api.client import REPORT_PAGE_CAP
from taglinc_ga4_mcp.auth import NotAuthenticatedError
from tests.conftest import CANARY_REFRESH


def _policy(attempts: int = 4) -> RetryPolicy:
    sleeps: list[float] = []
    return RetryPolicy(max_attempts=attempts, sleep=sleeps.append, rand=lambda: 1.0)


# ---- fake Admin API ---------------------------------------------------------------
@dataclass
class _Pager:
    response: Any

    @property
    def pages(self) -> Any:
        return iter([self.response])


@dataclass
class FakeAdmin:
    summaries: list[admin.AccountSummary] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    kwargs: list[dict[str, Any]] = field(default_factory=list)
    fail_first: Exception | None = None

    def list_account_summaries(self, request: dict[str, Any], **kwargs: Any) -> _Pager:
        self.requests.append(request)
        self.kwargs.append(kwargs)
        if self.fail_first is not None:
            error, self.fail_first = self.fail_first, None
            raise error
        start = int(request.get("page_token") or 0)
        size = request["page_size"]
        chunk = self.summaries[start : start + size]
        end = start + len(chunk)
        token = str(end) if end < len(self.summaries) else ""
        return _Pager(
            admin.ListAccountSummariesResponse(account_summaries=chunk, next_page_token=token)
        )

    def list_properties(self, request: dict[str, Any], **kwargs: Any) -> _Pager:
        self.requests.append(request)
        prop = admin.Property(
            name="properties/9",
            display_name="Shop",
            property_type=admin.PropertyType.PROPERTY_TYPE_ORDINARY,
            currency_code="EUR",
            time_zone="Europe/Berlin",
        )
        return _Pager(admin.ListPropertiesResponse(properties=[prop]))

    def list_key_events(self, request: dict[str, Any], **kwargs: Any) -> _Pager:
        self.requests.append(request)
        event = admin.KeyEvent(name=f"{request['parent']}/keyEvents/1", event_name="purchase")
        return _Pager(admin.ListKeyEventsResponse(key_events=[event]))

    def get_property(self, request: dict[str, Any], **kwargs: Any) -> admin.Property:
        self.requests.append(request)
        return admin.Property(name=request["name"], display_name="Shop")

    def get_data_retention_settings(
        self, request: dict[str, Any], **kwargs: Any
    ) -> admin.DataRetentionSettings:
        self.requests.append(request)
        return admin.DataRetentionSettings(
            name=request["name"],
            event_data_retention=admin.DataRetentionSettings.RetentionDuration.FOURTEEN_MONTHS,
        )


def _summaries(n: int) -> list[admin.AccountSummary]:
    return [
        admin.AccountSummary(account=f"accounts/{i}", display_name=f"Account {i}") for i in range(n)
    ]


# ---- fake Data API ----------------------------------------------------------------
@dataclass
class FakeData:
    total_rows: int = 0
    requests: list[dict[str, Any]] = field(default_factory=list)

    def run_report(self, request: dict[str, Any], **kwargs: Any) -> data.RunReportResponse:
        self.requests.append(request)
        offset, limit = request["offset"], request["limit"]
        rows = [
            data.Row(
                dimension_values=[data.DimensionValue(value=f"d{i}")],
                metric_values=[data.MetricValue(value=str(i))],
            )
            for i in range(offset, min(offset + limit, self.total_rows))
        ]
        return data.RunReportResponse(
            rows=rows,
            row_count=self.total_rows,
            metadata=data.ResponseMetaData(currency_code="USD", time_zone="UTC"),
            property_quota=data.PropertyQuota(
                tokens_per_day=data.QuotaStatus(consumed=len(self.requests), remaining=1000)
            ),
        )

    def batch_run_reports(
        self, request: dict[str, Any], **kwargs: Any
    ) -> data.BatchRunReportsResponse:
        self.requests.append(request)
        return data.BatchRunReportsResponse(
            reports=[data.RunReportResponse(row_count=0) for _ in request["requests"]]
        )

    def run_realtime_report(
        self, request: dict[str, Any], **kwargs: Any
    ) -> data.RunRealtimeReportResponse:
        self.requests.append(request)
        return data.RunRealtimeReportResponse(row_count=0)

    def run_pivot_report(
        self, request: dict[str, Any], **kwargs: Any
    ) -> data.RunPivotReportResponse:
        self.requests.append(request)
        return data.RunPivotReportResponse()

    def get_metadata(self, request: dict[str, Any], **kwargs: Any) -> data.Metadata:
        self.requests.append(request)
        return data.Metadata(
            name=request["name"],
            dimensions=[data.DimensionMetadata(api_name="country", ui_name="Country")],
            metrics=[data.MetricMetadata(api_name="sessions", type_=data.MetricType.TYPE_INTEGER)],
        )

    def check_compatibility(
        self, request: dict[str, Any], **kwargs: Any
    ) -> data.CheckCompatibilityResponse:
        self.requests.append(request)
        return data.CheckCompatibilityResponse()


def _client(admin_fake: Any = None, data_fake: Any = None, attempts: int = 4) -> Ga4Client:
    def no_creds() -> Any:
        raise AssertionError("fakes must not need credentials")

    return Ga4Client(
        no_creds, retry=_policy(attempts), admin_client=admin_fake, data_client=data_fake
    )


# ---- Admin pagination -------------------------------------------------------------
def test_list_pages_until_done_with_page_cap() -> None:
    fake = FakeAdmin(_summaries(450))
    page = _client(fake).list_account_summaries(max_items=1000)
    assert len(page.items) == 450
    assert page.next_page_token is None
    assert page.pages_fetched == 3
    assert [r["page_size"] for r in fake.requests] == [200, 200, 200]


def test_list_stops_at_max_items_with_exact_resume_token() -> None:
    fake = FakeAdmin(_summaries(12))
    client = _client(fake)
    first = client.list_account_summaries(max_items=5)
    assert [i["account"] for i in first.items] == [f"accounts/{i}" for i in range(5)]
    assert first.next_page_token == "5"
    assert first.has_more

    second = client.list_account_summaries(max_items=50, page_token=first.next_page_token)
    assert [i["account"] for i in second.items] == [f"accounts/{i}" for i in range(5, 12)]
    assert second.next_page_token is None


def test_library_retries_disabled_and_timeout_passed() -> None:
    fake = FakeAdmin(_summaries(1))
    _client(fake).list_account_summaries()
    assert fake.kwargs[0]["retry"] is None
    assert fake.kwargs[0]["timeout"] == 60.0


def test_list_retries_transient_error() -> None:
    fake = FakeAdmin(_summaries(3), fail_first=gexc.ServiceUnavailable("backend down"))
    page = _client(fake).list_account_summaries()
    assert len(page.items) == 3
    assert len(fake.requests) == 2


def test_max_items_bounds() -> None:
    with pytest.raises(Ga4ApiError, match="max_items"):
        _client(FakeAdmin()).list_account_summaries(max_items=0)


def test_list_properties_filter_and_enum_names() -> None:
    fake = FakeAdmin()
    page = _client(fake).list_properties("123")
    assert fake.requests[0]["filter"] == "parent:accounts/123"
    assert page.items[0]["property_type"] == "PROPERTY_TYPE_ORDINARY"
    assert page.items[0]["currency_code"] == "EUR"


@pytest.mark.parametrize("bad", ["abc", "accounts/x", "1" * 21])
def test_bad_account_id(bad: str) -> None:
    fake = FakeAdmin()
    with pytest.raises(Ga4ApiError) as exc:
        _client(fake).list_properties(bad)
    assert exc.value.kind == "invalid_argument"
    assert fake.requests == []


def test_property_scoped_lists_and_gets_normalize_ids() -> None:
    fake = FakeAdmin()
    client = _client(fake)
    events = client.list_key_events("42")
    assert fake.requests[-1]["parent"] == "properties/42"
    assert events.items[0]["event_name"] == "purchase"
    assert client.get_property("properties/42")["name"] == "properties/42"
    retention = client.get_data_retention_settings("42")
    assert fake.requests[-1]["name"] == "properties/42/dataRetentionSettings"
    assert retention["event_data_retention"] == "FOURTEEN_MONTHS"


def test_invalid_property_id_never_calls_api() -> None:
    fake = FakeAdmin()
    with pytest.raises(Ga4ApiError) as exc:
        _client(fake).get_property("properties/abc")
    assert exc.value.kind == "invalid_argument"
    assert fake.requests == []


# ---- Data API reports -------------------------------------------------------------
def test_small_report_single_page() -> None:
    fake = FakeData(total_rows=15)
    result = _client(data_fake=fake).run_report({"property": "7"})
    assert result.rows_returned == 15
    assert result.row_count == 15
    assert result.truncated is False
    assert result.next_offset is None
    assert result.pages_fetched == 1
    assert fake.requests[0]["return_property_quota"] is True
    assert fake.requests[0]["property"] == "properties/7"
    assert result.response["metadata"]["currency_code"] == "USD"


def test_large_report_pages_and_truncates_at_max_rows() -> None:
    fake = FakeData(total_rows=25_000)
    result = _client(data_fake=fake).run_report({"property": "7"}, max_rows=20_000)
    assert [r["limit"] for r in fake.requests] == [REPORT_PAGE_CAP, REPORT_PAGE_CAP]
    assert [r["offset"] for r in fake.requests] == [0, REPORT_PAGE_CAP]
    assert result.rows_returned == 20_000
    assert result.truncated is True
    assert result.next_offset == 20_000
    # Quota from the latest page is reported.
    assert result.response["property_quota"]["tokens_per_day"]["consumed"] == 2


def test_report_respects_request_limit_and_offset() -> None:
    fake = FakeData(total_rows=100)
    result = _client(data_fake=fake).run_report({"property": "7", "offset": 10, "limit": 5})
    assert fake.requests[0]["offset"] == 10
    assert result.rows_returned == 5
    assert result.response["rows"][0]["dimension_values"][0]["value"] == "d10"
    assert result.truncated is True
    assert result.next_offset == 15


def test_empty_report() -> None:
    result = _client(data_fake=FakeData(total_rows=0)).run_report({"property": "7"})
    assert result.rows_returned == 0
    assert result.truncated is False


@pytest.mark.parametrize(
    ("request_extra", "max_rows", "match"),
    [({}, 0, "max_rows"), ({"offset": -1}, 10, "offset"), ({}, 200_000, "max_rows")],
)
def test_report_argument_validation(
    request_extra: dict[str, Any], max_rows: int, match: str
) -> None:
    fake = FakeData(total_rows=10)
    with pytest.raises(Ga4ApiError, match=match):
        _client(data_fake=fake).run_report({"property": "7", **request_extra}, max_rows=max_rows)
    assert fake.requests == []


def test_batch_reports_limits_and_shape() -> None:
    fake = FakeData()
    client = _client(data_fake=fake)
    with pytest.raises(Ga4ApiError, match="1 to 5"):
        client.batch_run_reports("7", [{}] * 6)
    result = client.batch_run_reports("7", [{"property": "ignored"}, {}])
    body = fake.requests[0]
    assert body["property"] == "properties/7"
    assert all("property" not in r and r["return_property_quota"] for r in body["requests"])
    assert len(result["reports"]) == 2


def test_other_data_methods_normalize_property() -> None:
    fake = FakeData()
    client = _client(data_fake=fake)
    client.run_realtime_report({"property": "7"})
    client.run_pivot_report({"property": "properties/7"})
    client.check_compatibility({"property": "7"})
    meta = client.get_metadata("7")
    names = [r.get("property") or r.get("name") for r in fake.requests]
    assert names == ["properties/7", "properties/7", "properties/7", "properties/7/metadata"]
    assert meta["metrics"][0]["type_"] == "TYPE_INTEGER"


# ---- lazy client construction ------------------------------------------------------
def test_missing_login_surfaces_as_not_authenticated() -> None:
    def creds() -> Any:
        raise NotAuthenticatedError("Run `taglinc-ga4-mcp auth login`.")

    client = Ga4Client(creds, retry=_policy())
    with pytest.raises(Ga4ApiError) as exc:
        client.get_property("7")
    assert exc.value.kind == "not_authenticated"


def test_real_clients_build_offline_with_anonymous_credentials() -> None:
    client = Ga4Client(AnonymousCredentials)
    assert isinstance(client.admin, admin.AnalyticsAdminServiceClient)
    assert isinstance(client.data, data.BetaAnalyticsDataClient)


# ---- error mapping ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("exc", "kind", "retryable"),
    [
        (gexc.Unauthenticated("bad creds"), "auth", False),
        (
            gexc.PermissionDenied(
                "Google Analytics Data API has not been used in project 123 before"
            ),
            "api_disabled",
            False,
        ),
        (gexc.PermissionDenied("User does not have sufficient permissions"), "permission", False),
        (gexc.NotFound("Property not found"), "not_found", False),
        (gexc.InvalidArgument("Field foo is not a valid dimension"), "invalid_argument", False),
        (gexc.FailedPrecondition("incompatible"), "invalid_argument", False),
        (gexc.ResourceExhausted("Exhausted property tokens per day"), "quota_exhausted", False),
        (gexc.ResourceExhausted("Exhausted concurrent requests quota"), "rate_limited", True),
        (gexc.ServiceUnavailable("unavailable"), "unavailable", True),
        (gexc.InternalServerError("oops"), "unavailable", True),
        (gexc.DeadlineExceeded("slow"), "timeout", True),
        (gexc.RetryError("gave up", cause=None), "timeout", True),
        (auth_exc.RefreshError("invalid_grant"), "auth", False),
        (auth_exc.TransportError("offline"), "unavailable", True),
        (NotAuthenticatedError("login"), "not_authenticated", False),
        (ValueError("Unknown field for RunReportRequest: foo"), "invalid_argument", False),
        (RuntimeError("weird"), "internal", False),
    ],
)
def test_map_exception(exc: BaseException, kind: str, retryable: bool) -> None:
    error = map_exception(exc)
    assert error.kind == kind
    assert error.retryable is retryable
    info = error.to_info()
    assert info.kind == kind
    assert info.message


def test_http_status_and_hints() -> None:
    error = map_exception(gexc.PermissionDenied("SERVICE_DISABLED"))
    assert error.http_status == 403
    assert error.hint is not None and "Enable" in error.hint
    assert "7 days" in map_exception(auth_exc.RefreshError("invalid_grant: expired")).message


def test_error_messages_are_redacted_and_capped() -> None:
    error = map_exception(gexc.InvalidArgument(f"bad request refresh_token={CANARY_REFRESH}"))
    assert CANARY_REFRESH not in error.message
    long_error = map_exception(gexc.InvalidArgument("x" * 5000))
    assert len(long_error.message) <= 600


def test_map_exception_passthrough() -> None:
    original = Ga4ApiError("not_found", "nope")
    assert map_exception(original) is original


# ---- retry policy -----------------------------------------------------------------
def test_retry_backs_off_then_succeeds() -> None:
    sleeps: list[float] = []
    policy = RetryPolicy(max_attempts=4, base_delay_s=0.5, sleep=sleeps.append, rand=lambda: 1.0)
    calls: Any = iter([gexc.ServiceUnavailable("a"), gexc.DeadlineExceeded("b"), "ok"])

    def fn() -> str:
        value = next(calls)
        if isinstance(value, Exception):
            raise value
        return str(value)

    assert call_with_retry(fn, policy, operation="test") == "ok"
    assert sleeps == [0.5, 1.0]


def test_retry_gives_up_after_max_attempts() -> None:
    sleeps: list[float] = []
    policy = RetryPolicy(max_attempts=3, sleep=sleeps.append, rand=lambda: 1.0)
    attempts = 0

    def fn() -> None:
        nonlocal attempts
        attempts += 1
        raise gexc.ServiceUnavailable("down")

    with pytest.raises(Ga4ApiError) as exc:
        call_with_retry(fn, policy, operation="test")
    assert exc.value.kind == "unavailable"
    assert attempts == 3
    assert len(sleeps) == 2


def test_non_retryable_errors_fail_fast() -> None:
    sleeps: list[float] = []
    policy = RetryPolicy(sleep=sleeps.append)
    attempts = 0

    def fn() -> None:
        nonlocal attempts
        attempts += 1
        raise gexc.ResourceExhausted("Exhausted property tokens per day")

    with pytest.raises(Ga4ApiError) as exc:
        call_with_retry(fn, policy, operation="test")
    assert exc.value.kind == "quota_exhausted"
    assert attempts == 1
    assert sleeps == []


def test_delay_is_capped() -> None:
    policy = RetryPolicy(base_delay_s=1.0, max_delay_s=4.0, rand=lambda: 1.0)
    assert [policy.delay_for(n) for n in (1, 2, 3, 4, 5)] == [1.0, 2.0, 4.0, 4.0, 4.0]
