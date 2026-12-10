"""Deterministic metric math. Never invents values: missing or zero inputs give None."""

from __future__ import annotations

from taglinc_ga4_mcp.models import CalculatedMetric


def safe_ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator


def ratio_metric(
    name: str,
    numerator_name: str,
    numerator: float | None,
    denominator_name: str,
    denominator: float | None,
    *,
    digits: int = 4,
) -> CalculatedMetric:
    value = safe_ratio(numerator, denominator)
    note = None
    if value is None:
        note = (
            f"Not calculated: {denominator_name} is zero or missing."
            if numerator is not None
            else f"Not calculated: {numerator_name} is missing."
        )
    return CalculatedMetric(
        name=name,
        value=None if value is None else round(value, digits),
        formula=f"{numerator_name} / {denominator_name}",
        inputs={numerator_name: numerator, denominator_name: denominator},
        note=note,
    )


def change_metrics(
    metric: str, current: float | None, previous: float | None
) -> list[CalculatedMetric]:
    """Absolute and percentage change between two periods."""
    absolute = None if current is None or previous is None else current - previous
    pct = safe_ratio(absolute, previous)
    pct_note = None
    if pct is None:
        pct_note = (
            "Not calculated: previous value is zero."
            if previous == 0
            else "Not calculated: a value is missing."
        )
    inputs = {"current": current, "previous": previous}
    return [
        CalculatedMetric(
            name=f"{metric}_change",
            value=None if absolute is None else round(absolute, 4),
            formula="current - previous",
            inputs=inputs,
        ),
        CalculatedMetric(
            name=f"{metric}_change_pct",
            value=None if pct is None else round(pct * 100, 2),
            formula="(current - previous) / previous * 100",
            inputs=inputs,
            note=pct_note,
        ),
    ]
