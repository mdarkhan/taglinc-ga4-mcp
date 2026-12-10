"""Normalize Google API failures into one structured, secret-free error type."""

from __future__ import annotations

import re
from typing import Final, Literal

import google.api_core.exceptions as gexc
import google.auth.exceptions as auth_exc
from pydantic import BaseModel

from taglinc_ga4_mcp._logging import redact
from taglinc_ga4_mcp.auth.google_creds import explain_refresh_error
from taglinc_ga4_mcp.auth.manager import LOGIN_HINT, NotAuthenticatedError

ErrorKind = Literal[
    "not_authenticated",
    "auth",
    "permission",
    "api_disabled",
    "not_found",
    "invalid_argument",
    "quota_exhausted",
    "rate_limited",
    "unavailable",
    "timeout",
    "internal",
]

MAX_MESSAGE_CHARS: Final = 600

# Daily/hourly token quotas can't be fixed by retrying soon; concurrency limits can.
_QUOTA_WINDOW_RE: Final = re.compile(r"per (day|hour)|tokens? per|daily|hourly", re.IGNORECASE)
_API_DISABLED_RE: Final = re.compile(
    r"has not been used in project|is disabled|SERVICE_DISABLED|accessNotConfigured",
    re.IGNORECASE,
)

_RETRYABLE: Final = frozenset({"rate_limited", "unavailable", "timeout"})


class ErrorInfo(BaseModel):
    """JSON-able error payload for MCP tool results."""

    kind: ErrorKind
    message: str
    retryable: bool
    http_status: int | None = None
    hint: str | None = None


class Ga4ApiError(Exception):
    """A Google Analytics API call failed. ``str()`` is safe to show to users."""

    def __init__(
        self,
        kind: ErrorKind,
        message: str,
        *,
        http_status: int | None = None,
        hint: str | None = None,
    ) -> None:
        clean = _clean(message)
        super().__init__(clean)
        self.kind: ErrorKind = kind
        self.message = clean
        self.http_status = http_status
        self.hint = hint

    @property
    def retryable(self) -> bool:
        return self.kind in _RETRYABLE

    def to_info(self) -> ErrorInfo:
        return ErrorInfo(
            kind=self.kind,
            message=self.message,
            retryable=self.retryable,
            http_status=self.http_status,
            hint=self.hint,
        )


def _clean(message: str) -> str:
    text = redact(" ".join(message.split()))
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[: MAX_MESSAGE_CHARS - 1] + "…"
    return text


def map_exception(exc: BaseException) -> Ga4ApiError:  # noqa: PLR0911 - one return per case
    """Translate any exception raised by a Google client call into ``Ga4ApiError``."""
    if isinstance(exc, Ga4ApiError):
        return exc
    if isinstance(exc, NotAuthenticatedError):
        return Ga4ApiError("not_authenticated", str(exc), hint=LOGIN_HINT)
    if isinstance(exc, auth_exc.RefreshError):
        return Ga4ApiError(
            "auth", explain_refresh_error(exc), hint="Run `taglinc-ga4-mcp doctor --online`."
        )
    if isinstance(exc, auth_exc.TransportError):
        return Ga4ApiError("unavailable", "Could not reach Google's authentication service.")
    if isinstance(exc, auth_exc.DefaultCredentialsError):
        return Ga4ApiError("not_authenticated", "No Google credentials found.", hint=LOGIN_HINT)
    if isinstance(exc, gexc.GoogleAPICallError):
        return _map_call_error(exc)
    if isinstance(exc, gexc.RetryError):
        return Ga4ApiError("timeout", "The request kept failing until its deadline passed.")
    if isinstance(exc, (TypeError, ValueError)):
        # Raised locally by proto-plus when a request has unknown/ill-typed fields.
        return Ga4ApiError("invalid_argument", f"Invalid request: {exc}")
    return Ga4ApiError(
        "internal", f"Unexpected error calling Google Analytics ({type(exc).__name__})."
    )


def _map_call_error(exc: gexc.GoogleAPICallError) -> Ga4ApiError:  # noqa: PLR0911 - lookup table
    status = exc.code if isinstance(exc.code, int) else None
    text = exc.message or type(exc).__name__

    if isinstance(exc, gexc.Unauthenticated | gexc.Unauthorized):
        return Ga4ApiError(
            "auth",
            f"Google rejected the credentials: {text}",
            http_status=status,
            hint="Run `taglinc-ga4-mcp doctor --online`, then `auth login` if needed.",
        )
    if isinstance(exc, gexc.PermissionDenied | gexc.Forbidden):
        if _API_DISABLED_RE.search(text):
            return Ga4ApiError(
                "api_disabled",
                f"The Google Analytics API is not enabled for your Google Cloud project: {text}",
                http_status=status,
                hint="Enable the Google Analytics Data API and Admin API in Google Cloud "
                "Console (APIs & Services → Library), wait a few minutes, then retry.",
            )
        return Ga4ApiError(
            "permission",
            f"The connected Google account can't access this resource: {text}",
            http_status=status,
            hint="Check that this account has at least Viewer access to the GA4 property.",
        )
    if isinstance(exc, gexc.NotFound):
        return Ga4ApiError(
            "not_found",
            f"Not found: {text}",
            http_status=status,
            hint="Check the property/account ID. List accessible ones with ga4_list_accounts.",
        )
    if isinstance(
        exc, gexc.InvalidArgument | gexc.BadRequest | gexc.FailedPrecondition | gexc.OutOfRange
    ):
        return Ga4ApiError("invalid_argument", text, http_status=status)
    if isinstance(exc, gexc.ResourceExhausted | gexc.TooManyRequests):
        if _QUOTA_WINDOW_RE.search(text):
            return Ga4ApiError(
                "quota_exhausted",
                f"GA4 API quota exhausted: {text}",
                http_status=status,
                hint="GA4 property token quotas reset hourly/daily. Use narrower date ranges, "
                "fewer dimensions or smaller limits, and try again later.",
            )
        return Ga4ApiError("rate_limited", f"Too many requests: {text}", http_status=status)
    if isinstance(exc, gexc.DeadlineExceeded | gexc.GatewayTimeout):
        return Ga4ApiError("timeout", f"Request timed out: {text}", http_status=status)
    if isinstance(
        exc,
        gexc.ServiceUnavailable
        | gexc.BadGateway
        | gexc.InternalServerError
        | gexc.Unknown
        | gexc.Aborted,
    ):
        return Ga4ApiError(
            "unavailable",
            f"Google Analytics is temporarily unavailable: {text}",
            http_status=status,
        )
    return Ga4ApiError("internal", text, http_status=status)
