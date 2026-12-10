"""GA4 Data API and Admin API access: retries, pagination and normalized errors."""

from taglinc_ga4_mcp.api.client import Ga4Client, to_dict
from taglinc_ga4_mcp.api.errors import ErrorInfo, Ga4ApiError, map_exception
from taglinc_ga4_mcp.api.pagination import Page, ReportResult
from taglinc_ga4_mcp.api.retry import NO_RETRY, RetryPolicy, call_with_retry

__all__ = [
    "NO_RETRY",
    "ErrorInfo",
    "Ga4ApiError",
    "Ga4Client",
    "Page",
    "ReportResult",
    "RetryPolicy",
    "call_with_retry",
    "map_exception",
    "to_dict",
]
