"""Thin, retrying wrapper over the official GA4 Data API and Admin API clients.

All methods are synchronous (the official clients are). Tool code runs them in a worker
thread so the MCP event loop is never blocked. Results are plain JSON-able dicts with
enum names (not numbers) and snake_case field names.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from google.analytics import admin_v1beta, data_v1beta
from google.api_core.gapic_v1.client_info import ClientInfo
from google.auth.credentials import Credentials

from taglinc_ga4_mcp import __version__
from taglinc_ga4_mcp.api.errors import Ga4ApiError, map_exception
from taglinc_ga4_mcp.api.pagination import Page, ReportResult
from taglinc_ga4_mcp.api.retry import NO_RETRY, RetryPolicy, call_with_retry
from taglinc_ga4_mcp.config import ConfigError, normalize_property_id

DEFAULT_TIMEOUT_S: Final = 60.0
ADMIN_PAGE_CAP: Final = 200  # Admin API maximum page size
REPORT_PAGE_CAP: Final = 10_000  # rows per Data API call (API maximum is 250,000)
DEFAULT_MAX_ITEMS: Final = 200
DEFAULT_MAX_ROWS: Final = 10_000
MAX_ROWS_LIMIT: Final = 100_000
MAX_BATCH_REQUESTS: Final = 5  # GA4 batchRunReports limit

USER_AGENT: Final = f"taglinc-ga4-mcp/{__version__}"


def to_dict(message: Any) -> dict[str, Any]:
    """proto-plus message → dict with enum names and snake_case keys."""
    result: dict[str, Any] = type(message).to_dict(
        message, use_integers_for_enums=False, preserving_proto_field_name=True
    )
    return result


def property_name(property_id: str) -> str:
    try:
        return normalize_property_id(property_id)
    except ConfigError as exc:
        raise Ga4ApiError("invalid_argument", str(exc)) from None


def account_name(account_id: str) -> str:
    raw = account_id.strip().removeprefix("accounts/")
    if not raw.isdigit() or len(raw) > 20:
        raise Ga4ApiError(
            "invalid_argument", "GA4 account IDs must be numeric, e.g. 123 or accounts/123."
        )
    return f"accounts/{raw}"


def _bounded(value: int, *, low: int, high: int, name: str) -> int:
    if not low <= value <= high:
        raise Ga4ApiError("invalid_argument", f"{name} must be between {low} and {high}.")
    return value


class Ga4Client:
    def __init__(
        self,
        credentials: Callable[[], Credentials],
        *,
        retry: RetryPolicy | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        data_client: Any | None = None,
        admin_client: Any | None = None,
    ) -> None:
        self._credentials = credentials
        self._retry = retry or RetryPolicy()
        self._timeout = timeout_s
        self._data = data_client
        self._admin = admin_client

    # ---- lazy official clients ------------------------------------------------------
    def _client_info(self) -> ClientInfo:
        return ClientInfo(user_agent=USER_AGENT)  # type: ignore[no-untyped-call]

    @property
    def data(self) -> Any:
        if self._data is None:
            creds = self._call(self._credentials, "load credentials")
            self._data = data_v1beta.BetaAnalyticsDataClient(
                credentials=creds, client_info=self._client_info()
            )
        return self._data

    @property
    def admin(self) -> Any:
        if self._admin is None:
            creds = self._call(self._credentials, "load credentials")
            self._admin = admin_v1beta.AnalyticsAdminServiceClient(
                credentials=creds, client_info=self._client_info()
            )
        return self._admin

    def _call(self, fn: Callable[[], Any], operation: str) -> Any:
        return call_with_retry(fn, self._retry, operation=operation)

    def _rpc(self, method: Callable[..., Any], request: Any, operation: str) -> Any:
        # retry=None disables the library's own retries; our policy is the only one.
        return self._call(
            lambda: method(request=request, retry=None, timeout=self._timeout), operation
        )

    # ---- Admin API: paginated lists -------------------------------------------------
    def _list(
        self,
        method_name: str,
        request: dict[str, Any],
        items_field: str,
        *,
        max_items: int,
        page_token: str | None,
    ) -> Page:
        _bounded(max_items, low=1, high=10_000, name="max_items")
        items: list[dict[str, Any]] = []
        token = page_token or ""
        pages = 0
        method = getattr(self.admin, method_name)
        while True:
            remaining = max_items - len(items)
            page_request = {**request, "page_size": min(remaining, ADMIN_PAGE_CAP)}
            if token:
                page_request["page_token"] = token
            pager = self._rpc(method, page_request, method_name)
            response = next(iter(pager.pages))
            pages += 1
            items.extend(to_dict(item) for item in getattr(response, items_field))
            token = response.next_page_token or ""
            if not token or len(items) >= max_items:
                break
        return Page(items=items, next_page_token=token or None, pages_fetched=pages)

    def list_account_summaries(
        self, *, max_items: int = DEFAULT_MAX_ITEMS, page_token: str | None = None
    ) -> Page:
        return self._list(
            "list_account_summaries",
            {},
            "account_summaries",
            max_items=max_items,
            page_token=page_token,
        )

    def list_properties(
        self,
        account_id: str,
        *,
        show_deleted: bool = False,
        max_items: int = DEFAULT_MAX_ITEMS,
        page_token: str | None = None,
    ) -> Page:
        request = {"filter": f"parent:{account_name(account_id)}", "show_deleted": show_deleted}
        return self._list(
            "list_properties", request, "properties", max_items=max_items, page_token=page_token
        )

    def _list_under_property(
        self, method: str, field: str, property_id: str, max_items: int, page_token: str | None
    ) -> Page:
        request = {"parent": property_name(property_id)}
        return self._list(method, request, field, max_items=max_items, page_token=page_token)

    def list_data_streams(
        self, property_id: str, *, max_items: int = DEFAULT_MAX_ITEMS, page_token: str | None = None
    ) -> Page:
        return self._list_under_property(
            "list_data_streams", "data_streams", property_id, max_items, page_token
        )

    def list_custom_dimensions(
        self, property_id: str, *, max_items: int = DEFAULT_MAX_ITEMS, page_token: str | None = None
    ) -> Page:
        return self._list_under_property(
            "list_custom_dimensions", "custom_dimensions", property_id, max_items, page_token
        )

    def list_custom_metrics(
        self, property_id: str, *, max_items: int = DEFAULT_MAX_ITEMS, page_token: str | None = None
    ) -> Page:
        return self._list_under_property(
            "list_custom_metrics", "custom_metrics", property_id, max_items, page_token
        )

    def list_key_events(
        self, property_id: str, *, max_items: int = DEFAULT_MAX_ITEMS, page_token: str | None = None
    ) -> Page:
        return self._list_under_property(
            "list_key_events", "key_events", property_id, max_items, page_token
        )

    def list_google_ads_links(
        self, property_id: str, *, max_items: int = DEFAULT_MAX_ITEMS, page_token: str | None = None
    ) -> Page:
        return self._list_under_property(
            "list_google_ads_links", "google_ads_links", property_id, max_items, page_token
        )

    # ---- Admin API: single resources ------------------------------------------------
    def get_property(self, property_id: str) -> dict[str, Any]:
        request = {"name": property_name(property_id)}
        return to_dict(self._rpc(self.admin.get_property, request, "get_property"))

    def get_data_retention_settings(self, property_id: str) -> dict[str, Any]:
        request = {"name": f"{property_name(property_id)}/dataRetentionSettings"}
        return to_dict(
            self._rpc(
                self.admin.get_data_retention_settings, request, "get_data_retention_settings"
            )
        )

    # ---- Admin API: writes ------------------------------------------------------------
    # Writes are never retried automatically: if a request times out it may still have
    # been applied, and a blind retry could create a duplicate.
    def _mutate(self, method: Callable[..., Any], request: Any, operation: str) -> Any:
        return call_with_retry(
            lambda: method(request=request, retry=None, timeout=self._timeout),
            NO_RETRY,
            operation=operation,
        )

    def _child_name(self, property_id: str, collection: str, item_id: str) -> str:
        prop = property_name(property_id)
        raw = item_id.strip()
        prefix = f"{prop}/{collection}/"
        if raw.startswith("properties/"):
            if not raw.startswith(prefix):
                raise Ga4ApiError(
                    "invalid_argument", f"{raw} does not belong to {prop}/{collection}."
                )
            raw = raw.removeprefix(prefix)
        if not raw.isdigit() or len(raw) > 30:
            raise Ga4ApiError(
                "invalid_argument",
                f"Expected a numeric ID or a name like {prefix}123, got '{item_id}'.",
            )
        return prefix + raw

    def create_custom_dimension(self, property_id: str, body: dict[str, Any]) -> dict[str, Any]:
        request = {"parent": property_name(property_id), "custom_dimension": body}
        return to_dict(
            self._mutate(self.admin.create_custom_dimension, request, "create_custom_dimension")
        )

    def get_custom_dimension(self, property_id: str, item_id: str) -> dict[str, Any]:
        name = self._child_name(property_id, "customDimensions", item_id)
        return to_dict(
            self._rpc(self.admin.get_custom_dimension, {"name": name}, "get_custom_dimension")
        )

    def archive_custom_dimension(self, property_id: str, item_id: str) -> str:
        name = self._child_name(property_id, "customDimensions", item_id)
        self._mutate(
            self.admin.archive_custom_dimension, {"name": name}, "archive_custom_dimension"
        )
        return name

    def create_custom_metric(self, property_id: str, body: dict[str, Any]) -> dict[str, Any]:
        request = {"parent": property_name(property_id), "custom_metric": body}
        return to_dict(
            self._mutate(self.admin.create_custom_metric, request, "create_custom_metric")
        )

    def get_custom_metric(self, property_id: str, item_id: str) -> dict[str, Any]:
        name = self._child_name(property_id, "customMetrics", item_id)
        return to_dict(self._rpc(self.admin.get_custom_metric, {"name": name}, "get_custom_metric"))

    def archive_custom_metric(self, property_id: str, item_id: str) -> str:
        name = self._child_name(property_id, "customMetrics", item_id)
        self._mutate(self.admin.archive_custom_metric, {"name": name}, "archive_custom_metric")
        return name

    def create_key_event(self, property_id: str, body: dict[str, Any]) -> dict[str, Any]:
        request = {"parent": property_name(property_id), "key_event": body}
        return to_dict(self._mutate(self.admin.create_key_event, request, "create_key_event"))

    def delete_key_event(self, property_id: str, item_id: str) -> str:
        name = self._child_name(property_id, "keyEvents", item_id)
        self._mutate(self.admin.delete_key_event, {"name": name}, "delete_key_event")
        return name

    def update_data_retention_settings(
        self, property_id: str, settings: dict[str, Any], update_mask: list[str]
    ) -> dict[str, Any]:
        if not update_mask:
            raise Ga4ApiError("invalid_argument", "Nothing to update.")
        name = f"{property_name(property_id)}/dataRetentionSettings"
        request = {
            "data_retention_settings": {**settings, "name": name},
            "update_mask": {"paths": update_mask},
        }
        return to_dict(
            self._mutate(
                self.admin.update_data_retention_settings,
                request,
                "update_data_retention_settings",
            )
        )

    # ---- Data API -------------------------------------------------------------------
    def get_metadata(self, property_id: str) -> dict[str, Any]:
        request = {"name": f"{property_name(property_id)}/metadata"}
        return to_dict(self._rpc(self.data.get_metadata, request, "get_metadata"))

    def check_compatibility(self, request: dict[str, Any]) -> dict[str, Any]:
        body = {**request, "property": property_name(str(request.get("property", "")))}
        return to_dict(self._rpc(self.data.check_compatibility, body, "check_compatibility"))

    def run_report(
        self,
        request: dict[str, Any],
        *,
        max_rows: int = DEFAULT_MAX_ROWS,
    ) -> ReportResult:
        """Run a report, following offset/limit pages until ``max_rows`` or the end.

        ``request`` uses RunReportRequest field names. ``limit``/``offset`` in it are
        honoured as the starting window; property quota is always requested.
        """
        _bounded(max_rows, low=1, high=MAX_ROWS_LIMIT, name="max_rows")
        start = int(request.get("offset", 0) or 0)
        if start < 0:
            raise Ga4ApiError("invalid_argument", "offset must be >= 0.")
        cap = int(request.get("limit", 0) or 0) or max_rows
        wanted = min(cap, max_rows)
        base = {
            **request,
            "property": property_name(str(request.get("property", ""))),
            "return_property_quota": True,
        }

        merged: dict[str, Any] | None = None
        rows: list[dict[str, Any]] = []
        offset = start
        pages = 0
        row_count = 0
        while True:
            page_limit = min(wanted - len(rows), REPORT_PAGE_CAP)
            body = {**base, "offset": offset, "limit": page_limit}
            response = to_dict(self._rpc(self.data.run_report, body, "run_report"))
            pages += 1
            page_rows = response.get("rows", [])
            rows.extend(page_rows)
            row_count = int(response.get("row_count", 0) or 0)
            if merged is None:
                merged = response
            merged["property_quota"] = response.get("property_quota")  # latest is most current
            offset += len(page_rows)
            if not page_rows or len(rows) >= wanted or offset >= row_count:
                break

        if merged is None:  # unreachable: the loop always runs at least once
            raise Ga4ApiError("internal", "Report returned no response.")
        merged["rows"] = rows
        truncated = start + len(rows) < row_count
        return ReportResult(
            response=merged,
            row_count=row_count,
            rows_returned=len(rows),
            pages_fetched=pages,
            truncated=truncated,
            next_offset=start + len(rows) if truncated else None,
        )

    def batch_run_reports(self, property_id: str, requests: list[dict[str, Any]]) -> dict[str, Any]:
        if not 1 <= len(requests) <= MAX_BATCH_REQUESTS:
            raise Ga4ApiError(
                "invalid_argument", f"Batch reports accept 1 to {MAX_BATCH_REQUESTS} requests."
            )
        name = property_name(property_id)
        inner = []
        for req in requests:
            item = {k: v for k, v in req.items() if k != "property"}
            item["return_property_quota"] = True
            inner.append(item)
        body = {"property": name, "requests": inner}
        return to_dict(self._rpc(self.data.batch_run_reports, body, "batch_run_reports"))

    def run_pivot_report(self, request: dict[str, Any]) -> dict[str, Any]:
        body = {
            **request,
            "property": property_name(str(request.get("property", ""))),
            "return_property_quota": True,
        }
        return to_dict(self._rpc(self.data.run_pivot_report, body, "run_pivot_report"))

    def run_realtime_report(self, request: dict[str, Any]) -> dict[str, Any]:
        body = {
            **request,
            "property": property_name(str(request.get("property", ""))),
            "return_property_quota": True,
        }
        return to_dict(self._rpc(self.data.run_realtime_report, body, "run_realtime_report"))


__all__ = ["Ga4Client", "map_exception", "to_dict"]
