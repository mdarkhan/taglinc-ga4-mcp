"""Pagination results for Admin API list calls and Data API reports."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class Page(BaseModel):
    """Items from one or more API pages.

    ``next_page_token`` is set when more items exist; pass it back to continue exactly
    where this page stopped.
    """

    items: list[dict[str, Any]] = Field(default_factory=list)
    next_page_token: str | None = None
    pages_fetched: int = 0

    @property
    def has_more(self) -> bool:
        return self.next_page_token is not None


class ReportResult(BaseModel):
    """A Data API report, possibly assembled from several offset/limit pages."""

    response: dict[str, Any]
    row_count: int = Field(description="Total rows matching the query, as reported by GA4.")
    rows_returned: int
    pages_fetched: int
    truncated: bool = Field(description="True if more rows exist than were returned.")
    next_offset: int | None = Field(
        default=None, description="Offset to request the next rows, if truncated."
    )
