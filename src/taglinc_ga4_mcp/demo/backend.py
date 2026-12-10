"""Offline demo backends that stand in for the GA4 Admin and Data API clients.

They return real proto messages from the official libraries, so every tool runs through
the same validation, paging, shaping and safety code as with a real account. Data is
synthetic but deterministic and internally consistent (rows add up to totals, engaged
sessions never exceed sessions, revenue = purchases x price). Nothing touches the network.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any, Final, TypeVar

import google.api_core.exceptions as gexc
from google.analytics import admin_v1beta as admin
from google.analytics import data_v1beta as data

_T = TypeVar("_T")

DEMO_ACCOUNT: Final = "accounts/100000"
DEMO_PROPERTY: Final = "properties/200000"
DEMO_NOTE: Final = (
    "DEMO DATA: synthetic values from TagLinc demo mode, not from a real Google Analytics property."
)

BASE_DAILY_SESSIONS: Final = 1_200
MAX_COMBINATIONS: Final = 10_000

DIMENSION_VALUES: Final[dict[str, list[str]]] = {
    "country": ["Germany", "United States", "United Kingdom", "France", "Netherlands", "Spain"],
    "city": ["Berlin", "Munich", "London", "Paris", "Amsterdam", "New York"],
    "deviceCategory": ["mobile", "desktop", "tablet"],
    "sessionDefaultChannelGroup": [
        "Organic Search",
        "Direct",
        "Paid Search",
        "Paid Social",
        "Email",
        "Referral",
        "Organic Social",
        "Unassigned",
    ],
    "sessionSourceMedium": [
        "google / organic",
        "(direct) / (none)",
        "google / cpc",
        "facebook / paid",
        "newsletter / email",
        "bing / organic",
    ],
    "sessionSource": ["google", "(direct)", "facebook", "newsletter", "bing"],
    "sessionMedium": ["organic", "(none)", "cpc", "paid", "email"],
    "sessionCampaignName": [
        "(organic)",
        "(direct)",
        "spring_sale",
        "brand_search",
        "retargeting_q4",
        "newsletter_weekly",
    ],
    "landingPagePlusQueryString": [
        "/",
        "/products/espresso-machine",
        "/blog/how-to-brew-espresso",
        "/sale?utm_campaign=spring_sale",
        "/products/coffee-grinder",
        "/contact",
    ],
    "pagePath": [
        "/",
        "/products/espresso-machine",
        "/blog/how-to-brew-espresso",
        "/sale",
        "/products/coffee-grinder",
        "/cart",
    ],
    "unifiedScreenName": ["Home", "Espresso Machine", "How to brew espresso", "Sale", "Cart"],
    "eventName": [
        "page_view",
        "session_start",
        "first_visit",
        "user_engagement",
        "scroll",
        "view_item",
        "add_to_cart",
        "begin_checkout",
        "purchase",
        "generate_lead",
    ],
    "itemName": ["Espresso Machine", "Coffee Grinder", "Milk Frother", "Beans 1kg", "Cleaning Kit"],
    "customEvent:plan_type": ["free", "pro", "team"],
}

# Share weights that must look plausible (otherwise weights come from a stable hash).
FIXED_WEIGHTS: Final[dict[tuple[str, str], float]] = {
    ("sessionDefaultChannelGroup", "Organic Search"): 0.36,
    ("sessionDefaultChannelGroup", "Direct"): 0.22,
    ("sessionDefaultChannelGroup", "Paid Search"): 0.15,
    ("sessionDefaultChannelGroup", "Paid Social"): 0.09,
    ("sessionDefaultChannelGroup", "Email"): 0.07,
    ("sessionDefaultChannelGroup", "Referral"): 0.05,
    ("sessionDefaultChannelGroup", "Organic Social"): 0.03,
    ("sessionDefaultChannelGroup", "Unassigned"): 0.03,
    ("deviceCategory", "mobile"): 0.62,
    ("deviceCategory", "desktop"): 0.34,
    ("deviceCategory", "tablet"): 0.04,
}

EVENT_FACTORS: Final[dict[str, float]] = {
    "page_view": 2.9,
    "session_start": 1.0,
    "first_visit": 0.34,
    "user_engagement": 1.6,
    "scroll": 0.9,
    "view_item": 0.8,
    "add_to_cart": 0.12,
    "begin_checkout": 0.05,
    "purchase": 0.021,
    "generate_lead": 0.012,
}
KEY_EVENTS: Final = ("purchase", "generate_lead")
ITEM_PRICES: Final[dict[str, float]] = {
    "Espresso Machine": 449.0,
    "Coffee Grinder": 129.0,
    "Milk Frother": 59.0,
    "Beans 1kg": 24.9,
    "Cleaning Kit": 19.9,
}
AVG_ORDER_VALUE: Final = 58.4
AVG_SESSION_SECONDS: Final = 142.5

INT, FLOAT, CURRENCY, SECONDS = "TYPE_INTEGER", "TYPE_FLOAT", "TYPE_CURRENCY", "TYPE_SECONDS"
METRIC_TYPES: Final[dict[str, str]] = {
    "sessions": INT,
    "totalUsers": INT,
    "activeUsers": INT,
    "newUsers": INT,
    "engagedSessions": INT,
    "engagementRate": FLOAT,
    "bounceRate": FLOAT,
    "averageSessionDuration": SECONDS,
    "screenPageViews": INT,
    "eventCount": INT,
    "eventCountPerUser": FLOAT,
    "keyEvents": INT,
    "sessionKeyEventRate": FLOAT,
    "ecommercePurchases": INT,
    "totalPurchasers": INT,
    "purchaseRevenue": CURRENCY,
    "totalRevenue": CURRENCY,
    "averagePurchaseRevenue": CURRENCY,
    "itemRevenue": CURRENCY,
    "itemsPurchased": INT,
    "itemsViewed": INT,
}
# Ratio metrics are recomputed from summed components for totals.
RATIOS: Final[dict[str, tuple[str, str]]] = {
    "engagementRate": ("engagedSessions", "sessions"),
    "eventCountPerUser": ("eventCount", "totalUsers"),
    "sessionKeyEventRate": ("keyEvents", "sessions"),
    "averagePurchaseRevenue": ("purchaseRevenue", "ecommercePurchases"),
}


def _hash01(*parts: str) -> float:
    digest = hashlib.sha256("|".join(parts).encode()).digest()
    return int.from_bytes(digest[:4], "big") / 0xFFFFFFFF


def _ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def _recompute_ratios(m: dict[str, float]) -> None:
    for name, (num, den) in RATIOS.items():
        m[name] = round(_ratio(m[num], m[den]), 6)
    m["bounceRate"] = round(1 - m["engagementRate"], 6) if m["sessions"] else 0.0


def _derive(
    sessions: float, *, event: str | None = None, item: str | None = None
) -> dict[str, float]:
    """All demo metrics for one row from its session volume (consistent by construction)."""
    s = max(sessions, 0.0)
    m: dict[str, float] = {
        "sessions": round(s),
        "totalUsers": round(s * 0.78),
        "activeUsers": round(s * 0.76),
        "newUsers": round(s * 0.34),
        "engagedSessions": round(s * 0.61),
        "screenPageViews": round(s * 2.9),
        "eventCount": round(s * 7.4),
        "keyEvents": round(s * 0.033),
        "ecommercePurchases": round(s * 0.021),
        "itemsViewed": round(s * 0.8),
        "itemsPurchased": round(s * 0.026),
        "averageSessionDuration": AVG_SESSION_SECONDS,
    }
    m["totalPurchasers"] = round(m["ecommercePurchases"] * 0.93)
    m["purchaseRevenue"] = round(m["ecommercePurchases"] * AVG_ORDER_VALUE, 2)
    m["totalRevenue"] = m["purchaseRevenue"]
    m["itemRevenue"] = round(m["itemsPurchased"] * ITEM_PRICES.get(item or "", 45.0), 2)
    if event is not None:
        count = round(s * EVENT_FACTORS.get(event, 0.1))
        m["eventCount"] = count
        m["totalUsers"] = min(m["totalUsers"], round(count * 0.7))
        m["keyEvents"] = count if event in KEY_EVENTS else 0
        if event == "purchase":
            m["ecommercePurchases"] = count
            m["purchaseRevenue"] = m["totalRevenue"] = round(count * AVG_ORDER_VALUE, 2)
    _recompute_ratios(m)
    return m


def _resolve_date(value: str, today: date) -> date:
    if value == "today":
        return today
    if value == "yesterday":
        return today - timedelta(days=1)
    if value.endswith("daysAgo"):
        return today - timedelta(days=int(value.removesuffix("daysAgo")))
    return date.fromisoformat(value)


TREND_ANCHOR: Final = date(2026, 1, 1)
DAILY_GROWTH: Final = 0.0015  # about +4.6% per month
WEEKEND_FACTOR: Final = 0.78


def _day_volume(day: date, daily_sessions: float) -> float:
    """Deterministic sessions for one calendar day: trend x weekday pattern x noise."""
    trend = max(0.5, 1 + DAILY_GROWTH * (day - TREND_ANCHOR).days)
    weekday = WEEKEND_FACTOR if day.weekday() >= 5 else 1.0
    noise = 0.9 + 0.2 * _hash01("day", day.isoformat())
    # Whole sessions per day, so period totals are exact sums of the daily rows.
    return float(round(daily_sessions * trend * weekday * noise))


def _range_days(date_range: dict[str, Any], today: date) -> list[date]:
    start = _resolve_date(str(date_range["start_date"]), today)
    end = _resolve_date(str(date_range["end_date"]), today)
    days = min(max((end - start).days + 1, 1), 3650)
    return [start + timedelta(days=i) for i in range(days)]


def _values_for(dimension: str, days: list[date]) -> list[str]:
    if dimension == "date":
        return [d.strftime("%Y%m%d") for d in days]
    values = DIMENSION_VALUES.get(dimension)
    if values is None:
        raise gexc.InvalidArgument(
            f"Field {dimension} is not a valid dimension. Use ga4_get_metadata to list valid "
            "dimensions."
        )
    return values


def _weights(dimension: str, values: list[str]) -> dict[str, float]:
    raw = {v: FIXED_WEIGHTS.get((dimension, v), 0.25 + _hash01(dimension, v)) for v in values}
    total = sum(raw.values())
    return {v: w / total for v, w in raw.items()}


# ---- filters ---------------------------------------------------------------------------
def _match_string(value: str, spec: dict[str, Any]) -> bool:
    target = str(spec.get("value", ""))
    case = bool(spec.get("case_sensitive"))
    a, b = (value, target) if case else (value.lower(), target.lower())
    kind = spec.get("match_type", "EXACT")
    if kind == "BEGINS_WITH":
        return a.startswith(b)
    if kind == "ENDS_WITH":
        return a.endswith(b)
    if kind == "CONTAINS":
        return b in a
    if kind in {"FULL_REGEXP", "PARTIAL_REGEXP"}:
        flags = 0 if case else re.IGNORECASE
        matcher = re.fullmatch if kind == "FULL_REGEXP" else re.search
        return matcher(target, value, flags) is not None
    return a == b


def _numeric(spec: dict[str, Any]) -> float:
    value = spec.get("value", {})
    return float(value.get("int64_value", value.get("double_value", 0)))


def _passes(expr: dict[str, Any] | None, row: dict[str, Any]) -> bool:  # noqa: PLR0911
    if not expr:
        return True
    if "and_group" in expr:
        return all(_passes(e, row) for e in expr["and_group"]["expressions"])
    if "or_group" in expr:
        return any(_passes(e, row) for e in expr["or_group"]["expressions"])
    if "not_expression" in expr:
        return not _passes(expr["not_expression"], row)
    flt = expr["filter"]
    field = flt["field_name"]
    if "numeric_filter" in flt:
        actual = float(row["metrics"].get(field, 0))
        limit = _numeric(flt["numeric_filter"])
        op = flt["numeric_filter"].get("operation", "EQUAL")
        return {
            "EQUAL": actual == limit,
            "LESS_THAN": actual < limit,
            "LESS_THAN_OR_EQUAL": actual <= limit,
            "GREATER_THAN": actual > limit,
            "GREATER_THAN_OR_EQUAL": actual >= limit,
        }.get(op, False)
    value = str(row["dims"].get(field, ""))
    if "in_list_filter" in flt:
        spec = flt["in_list_filter"]
        options = spec.get("values", [])
        if spec.get("case_sensitive"):
            return value in options
        return value.lower() in {o.lower() for o in options}
    return _match_string(value, flt.get("string_filter", {}))


def _metric_key(name: str) -> Callable[[dict[str, Any]], float]:
    def key(row: dict[str, Any]) -> float:
        return float(row["metrics"].get(name, 0))

    return key


def _dimension_key(name: str) -> Callable[[dict[str, Any]], str]:
    def key(row: dict[str, Any]) -> str:
        return str(row["dims"].get(name, ""))

    return key


def _format_metric(name: str, value: float) -> str:
    if METRIC_TYPES[name] == INT:
        return str(round(value))
    return repr(round(float(value), 6))


def _proto_row(
    row: dict[str, Any], dims: list[str], metrics: list[str], *, total: bool = False
) -> data.Row:
    missing = "RESERVED_TOTAL" if total else ""
    return data.Row(
        dimension_values=[
            data.DimensionValue(value=str(row["dims"].get(d, missing))) for d in dims
        ],
        metric_values=[
            data.MetricValue(value=_format_metric(m, row["metrics"][m])) for m in metrics
        ],
    )


def _headers(metrics: list[str]) -> list[data.MetricHeader]:
    return [
        data.MetricHeader(name=m, type_=getattr(data.MetricType, METRIC_TYPES[m])) for m in metrics
    ]


class DemoData:
    """Stand-in for ``BetaAnalyticsDataClient``."""

    def __init__(self, today: date | None = None) -> None:
        self._today = today

    @property
    def today(self) -> date:
        return self._today or date.today()

    @staticmethod
    def _check_property(name: str) -> None:
        prop = name.split("/metadata", maxsplit=1)[0]
        if prop != DEMO_PROPERTY:
            raise gexc.NotFound(
                f"{prop} was not found. Demo mode has one property: {DEMO_PROPERTY}."
            )

    def _rows(
        self,
        dimensions: list[str],
        metrics: list[str],
        date_ranges: list[dict[str, Any]],
        *,
        daily_sessions: float = BASE_DAILY_SESSIONS,
    ) -> tuple[list[dict[str, Any]], bool]:
        for metric in metrics:
            if metric not in METRIC_TYPES:
                raise gexc.InvalidArgument(
                    f"Field {metric} is not a valid metric. Use ga4_get_metadata to list valid "
                    "metrics."
                )
        rows: list[dict[str, Any]] = []
        capped = False
        multi = len(date_ranges) > 1
        for index, date_range in enumerate(date_ranges):
            days = _range_days(date_range, self.today)
            range_name = str(date_range.get("name") or f"date_range_{index}")
            # Each calendar day has a fixed volume, so the same dates always give the same
            # numbers, whatever their position in the request, and daily rows sum to totals.
            day_volumes = {d.strftime("%Y%m%d"): _day_volume(d, daily_sessions) for d in days}
            volume = sum(day_volumes.values())
            value_lists = [_values_for(d, days) for d in dimensions]
            weights = [
                {v: day_volumes[v] / volume for v in vals} if d == "date" else _weights(d, vals)
                for d, vals in zip(dimensions, value_lists, strict=True)
            ]
            combos = list(itertools.islice(itertools.product(*value_lists), MAX_COMBINATIONS + 1))
            if len(combos) > MAX_COMBINATIONS:
                capped = True
                combos = combos[:MAX_COMBINATIONS]
            for combo in combos:
                share = 1.0
                for dim, value, weight in zip(dimensions, combo, weights, strict=True):
                    if dim == "eventName":
                        continue  # events are counted from sessions below, not a split
                    share *= weight[value]
                dims = dict(zip(dimensions, combo, strict=True))
                full = _derive(
                    volume * share, event=dims.get("eventName"), item=dims.get("itemName")
                )
                if multi:
                    dims["dateRange"] = range_name
                rows.append({"dims": dims, "metrics": full, "range": range_name})
        return rows, capped

    def run_report(self, request: dict[str, Any], **_: Any) -> data.RunReportResponse:
        self._check_property(request["property"])
        dimensions = [d["name"] for d in request.get("dimensions", [])]
        metrics = [m["name"] for m in request.get("metrics", [])]
        date_ranges = request.get("date_ranges") or [
            {"start_date": "28daysAgo", "end_date": "yesterday"}
        ]
        rows, capped = self._rows(dimensions, metrics, date_ranges)
        rows = [
            r
            for r in rows
            if _passes(request.get("dimension_filter"), r)
            and _passes(request.get("metric_filter"), r)
        ]
        for order in reversed(request.get("order_bys", [])):
            desc = bool(order.get("desc"))
            if "metric" in order:
                rows.sort(key=_metric_key(order["metric"]["metric_name"]), reverse=desc)
            elif "dimension" in order:
                rows.sort(key=_dimension_key(order["dimension"]["dimension_name"]), reverse=desc)

        out_dims = dimensions + (["dateRange"] if len(date_ranges) > 1 else [])
        offset = int(request.get("offset", 0) or 0)
        limit = int(request.get("limit", 0) or 10_000)
        page = rows[offset : offset + limit]

        totals = []
        if "TOTAL" in (request.get("metric_aggregations") or []):
            groups: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                groups.setdefault(r["range"], []).append(r)
            for range_name, members in groups.items():
                summed = {k: float(sum(m["metrics"][k] for m in members)) for k in METRIC_TYPES}
                summed["averageSessionDuration"] = AVG_SESSION_SECONDS
                _recompute_ratios(summed)
                dims = {"dateRange": range_name} if len(date_ranges) > 1 else {}
                totals.append({"dims": dims, "metrics": summed})

        return data.RunReportResponse(
            dimension_headers=[data.DimensionHeader(name=d) for d in out_dims],
            metric_headers=_headers(metrics),
            rows=[_proto_row(r, out_dims, metrics) for r in page],
            totals=[_proto_row(t, out_dims, metrics, total=True) for t in totals],
            row_count=len(rows),
            metadata=data.ResponseMetaData(
                currency_code="EUR",
                time_zone="Europe/Berlin",
                data_loss_from_other_row=capped,
            ),
            property_quota=data.PropertyQuota(
                tokens_per_day=data.QuotaStatus(consumed=12, remaining=199_988),
                tokens_per_hour=data.QuotaStatus(consumed=12, remaining=39_988),
            ),
        )

    def batch_run_reports(self, request: dict[str, Any], **_: Any) -> data.BatchRunReportsResponse:
        self._check_property(request["property"])
        reports = [
            self.run_report({**r, "property": request["property"]}) for r in request["requests"]
        ]
        return data.BatchRunReportsResponse(reports=reports)

    def run_pivot_report(self, request: dict[str, Any], **_: Any) -> data.RunPivotReportResponse:
        self._check_property(request["property"])
        return data.RunPivotReportResponse()

    def run_realtime_report(
        self, request: dict[str, Any], **_: Any
    ) -> data.RunRealtimeReportResponse:
        self._check_property(request["property"])
        dimensions = [d["name"] for d in request.get("dimensions", [])]
        metrics = [m["name"] for m in request.get("metrics", [])]
        today = self.today.isoformat()
        rows, _capped = self._rows(
            dimensions, metrics, [{"start_date": today, "end_date": today}], daily_sessions=55
        )
        limit = int(request.get("limit", 0) or 10_000)
        if metrics:
            rows.sort(key=lambda r: r["metrics"].get(metrics[0], 0), reverse=True)
        return data.RunRealtimeReportResponse(
            dimension_headers=[data.DimensionHeader(name=d) for d in dimensions],
            metric_headers=_headers(metrics),
            rows=[_proto_row(r, dimensions, metrics) for r in rows[:limit]],
            row_count=len(rows),
        )

    def get_metadata(self, request: dict[str, Any], **_: Any) -> data.Metadata:
        self._check_property(request["name"])
        dims = [*DIMENSION_VALUES, "date"]
        return data.Metadata(
            name=request["name"],
            dimensions=[
                data.DimensionMetadata(
                    api_name=d,
                    ui_name=d.split(":")[-1].replace("_", " ").title(),
                    custom_definition=d.startswith("custom"),
                )
                for d in dims
            ],
            metrics=[
                data.MetricMetadata(api_name=m, ui_name=m, type_=getattr(data.MetricType, t))
                for m, t in METRIC_TYPES.items()
            ],
        )

    def check_compatibility(
        self, request: dict[str, Any], **_: Any
    ) -> data.CheckCompatibilityResponse:
        self._check_property(request["property"])
        return data.CheckCompatibilityResponse(
            dimension_compatibilities=[
                data.DimensionCompatibility(
                    dimension_metadata=data.DimensionMetadata(api_name=d["name"]),
                    compatibility=data.Compatibility.COMPATIBLE,
                )
                for d in request.get("dimensions", [])
            ],
            metric_compatibilities=[
                data.MetricCompatibility(
                    metric_metadata=data.MetricMetadata(api_name=m["name"]),
                    compatibility=data.Compatibility.COMPATIBLE,
                )
                for m in request.get("metrics", [])
            ],
        )


class DemoAdmin:
    """Stand-in for ``AnalyticsAdminServiceClient`` with in-memory, mutable state."""

    def __init__(self) -> None:
        self.custom_dimensions: list[admin.CustomDimension] = [
            admin.CustomDimension(
                name=f"{DEMO_PROPERTY}/customDimensions/1",
                parameter_name="plan_type",
                display_name="Plan type",
                scope=admin.CustomDimension.DimensionScope.EVENT,
            ),
            admin.CustomDimension(
                name=f"{DEMO_PROPERTY}/customDimensions/2",
                parameter_name="customer_tier",
                display_name="Customer tier",
                scope=admin.CustomDimension.DimensionScope.USER,
            ),
        ]
        self.custom_metrics: list[admin.CustomMetric] = [
            admin.CustomMetric(
                name=f"{DEMO_PROPERTY}/customMetrics/1",
                parameter_name="cart_value",
                display_name="Cart value",
                measurement_unit=admin.CustomMetric.MeasurementUnit.CURRENCY,
                scope=admin.CustomMetric.MetricScope.EVENT,
                restricted_metric_type=[admin.CustomMetric.RestrictedMetricType.REVENUE_DATA],
            )
        ]
        self.key_events: list[admin.KeyEvent] = [
            admin.KeyEvent(
                name=f"{DEMO_PROPERTY}/keyEvents/1",
                event_name="purchase",
                deletable=False,
                counting_method=admin.KeyEvent.CountingMethod.ONCE_PER_EVENT,
            ),
            admin.KeyEvent(
                name=f"{DEMO_PROPERTY}/keyEvents/2",
                event_name="generate_lead",
                deletable=True,
                custom=True,
                counting_method=admin.KeyEvent.CountingMethod.ONCE_PER_SESSION,
            ),
        ]
        self.retention = admin.DataRetentionSettings(
            name=f"{DEMO_PROPERTY}/dataRetentionSettings",
            event_data_retention=admin.DataRetentionSettings.RetentionDuration.FOURTEEN_MONTHS,
            reset_user_data_on_new_activity=True,
        )
        self._next_id = 100

    # ---- helpers -----------------------------------------------------------------------
    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    @staticmethod
    def _check(parent: str) -> None:
        if not parent.startswith(DEMO_PROPERTY):
            raise gexc.NotFound(
                f"{parent} was not found. Demo mode has one property: {DEMO_PROPERTY}."
            )

    @staticmethod
    def _page(
        response_type: Any, field: str, items: list[Any], request: dict[str, Any]
    ) -> SimpleNamespace:
        start = int(request.get("page_token") or 0)
        size = int(request.get("page_size") or 50)
        chunk = items[start : start + size]
        end = start + len(chunk)
        token = str(end) if end < len(items) else ""
        response = response_type(**{field: chunk, "next_page_token": token})
        return SimpleNamespace(pages=iter([response]))

    @staticmethod
    def _find(items: Iterable[_T], name: str) -> _T:
        for item in items:
            if getattr(item, "name", None) == name:
                return item
        raise gexc.NotFound(f"{name} was not found.")

    def _property(self) -> admin.Property:
        return admin.Property(
            name=DEMO_PROPERTY,
            parent=DEMO_ACCOUNT,
            display_name="TagLinc Demo Shop",
            property_type=admin.PropertyType.PROPERTY_TYPE_ORDINARY,
            time_zone="Europe/Berlin",
            currency_code="EUR",
            industry_category=admin.IndustryCategory.SHOPPING,
            service_level=admin.ServiceLevel.GOOGLE_ANALYTICS_STANDARD,
        )

    # ---- reads -------------------------------------------------------------------------
    def list_account_summaries(self, request: dict[str, Any], **_: Any) -> SimpleNamespace:
        summary = admin.AccountSummary(
            name="accountSummaries/100000",
            account=DEMO_ACCOUNT,
            display_name="TagLinc Demo Account",
            property_summaries=[
                admin.PropertySummary(
                    property=DEMO_PROPERTY,
                    display_name="TagLinc Demo Shop",
                    property_type=admin.PropertyType.PROPERTY_TYPE_ORDINARY,
                    parent=DEMO_ACCOUNT,
                )
            ],
        )
        return self._page(
            admin.ListAccountSummariesResponse, "account_summaries", [summary], request
        )

    def list_properties(self, request: dict[str, Any], **_: Any) -> SimpleNamespace:
        parent = str(request.get("filter", "")).removeprefix("parent:")
        props = [self._property()] if parent == DEMO_ACCOUNT else []
        return self._page(admin.ListPropertiesResponse, "properties", props, request)

    def get_property(self, request: dict[str, Any], **_: Any) -> admin.Property:
        self._check(request["name"])
        return self._property()

    def list_data_streams(self, request: dict[str, Any], **_: Any) -> SimpleNamespace:
        self._check(request["parent"])
        stream = admin.DataStream(
            name=f"{DEMO_PROPERTY}/dataStreams/300000",
            type_=admin.DataStream.DataStreamType.WEB_DATA_STREAM,
            display_name="demo-shop.example",
            web_stream_data=admin.DataStream.WebStreamData(
                measurement_id="G-DEMO000000", default_uri="https://demo-shop.example"
            ),
        )
        return self._page(admin.ListDataStreamsResponse, "data_streams", [stream], request)

    def list_custom_dimensions(self, request: dict[str, Any], **_: Any) -> SimpleNamespace:
        self._check(request["parent"])
        return self._page(
            admin.ListCustomDimensionsResponse, "custom_dimensions", self.custom_dimensions, request
        )

    def list_custom_metrics(self, request: dict[str, Any], **_: Any) -> SimpleNamespace:
        self._check(request["parent"])
        return self._page(
            admin.ListCustomMetricsResponse, "custom_metrics", self.custom_metrics, request
        )

    def list_key_events(self, request: dict[str, Any], **_: Any) -> SimpleNamespace:
        self._check(request["parent"])
        return self._page(admin.ListKeyEventsResponse, "key_events", self.key_events, request)

    def list_google_ads_links(self, request: dict[str, Any], **_: Any) -> SimpleNamespace:
        self._check(request["parent"])
        link = admin.GoogleAdsLink(
            name=f"{DEMO_PROPERTY}/googleAdsLinks/400000",
            customer_id="1234567890",
            ads_personalization_enabled=True,
        )
        return self._page(admin.ListGoogleAdsLinksResponse, "google_ads_links", [link], request)

    def get_data_retention_settings(
        self, request: dict[str, Any], **_: Any
    ) -> admin.DataRetentionSettings:
        self._check(request["name"])
        return self.retention

    def get_custom_dimension(self, request: dict[str, Any], **_: Any) -> admin.CustomDimension:
        return self._find(self.custom_dimensions, request["name"])

    def get_custom_metric(self, request: dict[str, Any], **_: Any) -> admin.CustomMetric:
        return self._find(self.custom_metrics, request["name"])

    # ---- writes (in memory only) ---------------------------------------------------------
    def create_custom_dimension(self, request: dict[str, Any], **_: Any) -> admin.CustomDimension:
        self._check(request["parent"])
        item = admin.CustomDimension(
            mapping=request["custom_dimension"],
            name=f"{DEMO_PROPERTY}/customDimensions/{self._new_id()}",
        )
        self.custom_dimensions.append(item)
        return item

    def archive_custom_dimension(self, request: dict[str, Any], **_: Any) -> None:
        self.custom_dimensions.remove(self._find(self.custom_dimensions, request["name"]))

    def create_custom_metric(self, request: dict[str, Any], **_: Any) -> admin.CustomMetric:
        self._check(request["parent"])
        item = admin.CustomMetric(
            mapping=request["custom_metric"],
            name=f"{DEMO_PROPERTY}/customMetrics/{self._new_id()}",
        )
        self.custom_metrics.append(item)
        return item

    def archive_custom_metric(self, request: dict[str, Any], **_: Any) -> None:
        self.custom_metrics.remove(self._find(self.custom_metrics, request["name"]))

    def create_key_event(self, request: dict[str, Any], **_: Any) -> admin.KeyEvent:
        self._check(request["parent"])
        item = admin.KeyEvent(
            mapping=request["key_event"],
            name=f"{DEMO_PROPERTY}/keyEvents/{self._new_id()}",
            deletable=True,
            custom=True,
        )
        self.key_events.append(item)
        return item

    def delete_key_event(self, request: dict[str, Any], **_: Any) -> None:
        self.key_events.remove(self._find(self.key_events, request["name"]))

    def update_data_retention_settings(
        self, request: dict[str, Any], **_: Any
    ) -> admin.DataRetentionSettings:
        changes = request["data_retention_settings"]
        for path in request["update_mask"]["paths"]:
            setattr(self.retention, path, changes[path])
        return self.retention
