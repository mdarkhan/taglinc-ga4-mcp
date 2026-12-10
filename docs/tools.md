# Tools reference

Tools are registered only when their capability group is enabled in
`TAGLINC_GA4_CAPABILITIES` (default `read,analyze`, which are read-only). Write tools are
described in [CREATE / UPDATE / DELETE](#create--update--delete-off-by-default).

To try the tools without a Google account, see [demo mode](demo.md).

Most tools take an optional `property_id` (`123456789` or `properties/123456789`). If it's
omitted, `TAGLINC_GA4_DEFAULT_PROPERTY` is used. Dates accept `YYYY-MM-DD`, `today`,
`yesterday` or `NdaysAgo`; the default range is the last 28 complete days
(`28daysAgo` → `yesterday`).

## READ

| Tool | What it returns |
|---|---|
| `ga4_server_info` | Server version, enabled groups, demo mode, non-secret auth status |
| `ga4_list_accounts` | Accounts with their properties (account summaries). Start here |
| `ga4_list_properties` | Properties of one account (time zone, currency, industry) |
| `ga4_get_property` | One property's settings |
| `ga4_list_data_streams` | Web/app data streams, incl. measurement IDs |
| `ga4_list_custom_definitions` | Custom dimensions and custom metrics |
| `ga4_list_key_events` | Events marked as key events (conversions) |
| `ga4_list_google_ads_links` | Linked Google Ads accounts |
| `ga4_get_metadata` | Dimension/metric API names, with `search`, `kind` and `custom_only` filters |

List tools return `items`, `count` and `next_page_token`. Pass the token back to continue.

## ANALYZE

| Tool | What it does |
|---|---|
| `ga4_run_report` | Any dimensions (≤ 9) and metrics (≤ 10), filters, sorting, ≤ 4 date ranges, totals, `limit`/`offset` paging |
| `ga4_realtime_report` | Last 30 minutes (60 on GA4 360) |
| `ga4_check_compatibility` | Whether dimensions and metrics can be combined |
| `ga4_overview` | Users, new users, sessions, engaged sessions, engagement rate, page views; calculated pages per session; optional previous-period comparison |
| `ga4_landing_pages` | Landing pages by sessions, with users, engagement, key events and revenue |
| `ga4_traffic_acquisition` | By channel, source/medium, source, medium or campaign |
| `ga4_event_report` | Event counts, users and events per user, optionally for chosen events |
| `ga4_key_event_report` | Key events by event, channel or source/medium |
| `ga4_ecommerce_report` | Purchase revenue, purchases, average purchase revenue and purchasers (totals, or by item, channel or date) |
| `ga4_compare_periods` | Metric totals for two periods, with absolute and % change |
| `ga4_property_diagnostics` | Setup health checks (see below) |

### Filters

```json
{
  "dimension_filters": [
    {"field": "country", "value": "Germany"},
    {"field": "eventName", "in_list": ["purchase", "sign_up"]},
    {"field": "pagePath", "match_type": "BEGINS_WITH", "value": "/blog", "exclude": true}
  ],
  "metric_filters": [{"field": "sessions", "operation": "GREATER_THAN", "value": 10}],
  "order_by": [{"field": "sessions", "kind": "metric", "descending": true}]
}
```

Several filters of the same kind are combined with AND.

## CREATE / UPDATE / DELETE (off by default)

Enable with `TAGLINC_GA4_CAPABILITIES`, e.g. `read,analyze,create`. See
[security.md](security.md) for the full safety model.

| Group | Tool | Change |
|---|---|---|
| create | `ga4_create_custom_dimension` | New event/user/item-scoped custom dimension |
| create | `ga4_create_custom_metric` | New event-scoped custom metric |
| create | `ga4_create_key_event` | Mark an event as a key event |
| update | `ga4_update_data_retention` | Event data retention / reset on new activity |
| delete | `ga4_archive_custom_dimension` | Archive (can't be undone) |
| delete | `ga4_archive_custom_metric` | Archive (can't be undone) |
| delete | `ga4_delete_key_event` | Stop counting an event as a key event |

Every write is two calls:

1. Call without `confirmation_token`. You get `status: "preview"` with `changes`,
   `warnings`, `irreversible`, `requires_acknowledgement`, a `confirmation_token` and
   `expires_at`.
2. Show the preview to the user and wait for their reply. After they approve, call again
   with **the same parameters** plus the `confirmation_token`. Add `acknowledge_risk: true`
   when the preview requires it.
3. The person is asked once more, outside the chat: by the client (elicitation) or a native
   dialog. If they decline, nothing changes. See [security](security.md).

   The result is `status: "applied"`, with the API result, an `audit_id` and
   `human_confirmation`:
   - `elicitation`: approved in the client's own form.
   - `dialog`: approved in TagLinc's native dialog.
   - `agent_only`: no person was asked, because the user set
     `TAGLINC_GA4_WRITE_APPROVAL=agent`.

If nothing would change, the tool returns `status: "no_change"` and no token.

## Report output

Every report uses the same envelope, so an agent can combine results from several TagLinc
servers:

| Field | Meaning |
|---|---|
| `observed` | Rows exactly as GA4 returned them: `{"dimensions": {...}, "metrics": {...}}`. Integers stay integers |
| `totals` | GA4's TOTAL rows, when requested |
| `calculated` | Values derived by TagLinc, each with its `formula`, `inputs` and a `note` when it can't be computed (e.g. division by zero gives `null`, never an invented number) |
| `data_quality` | `sampled`, `thresholded` (privacy thresholds), `data_loss_from_other_row`, plus readable notes |
| `row_count` / `rows_returned` / `truncated` / `next_offset` | Paging. Call again with `offset = next_offset` for more |
| `time_zone`, `currency_code` | Property settings the numbers are expressed in |
| `quota` | GA4 token quota consumed and remaining |
| `notes` | Interpretation caveats, e.g. attribution differences |

**Attribution:** acquisition reports use session-scoped dimensions. Their key-event counts
can differ from GA4 Advertising reports and from ad platforms such as Google Ads or Meta,
because attribution models and windows differ. Don't add conversions up across platforms.

## Diagnostics checks

`ga4_property_diagnostics` reports `ok`, `warning`, `info` or `error` for each check, with
evidence and a recommendation:

- **Property settings:** time zone and currency are set.
- **Data retention:** warns at 2 months.
- **Data streams:** at least one exists.
- **Key events:** at least one is defined.
- **Google Ads links:** whether any are present.
- **Unassigned traffic:** warns when more than 10% of the last 28 days' sessions are "Unassigned".

If one check fails (for example, for lack of permission), it's reported as `error` and the
others still run. The checks read configuration and reported data through the API only; they
don't test live tags on your website.

## Errors

Failed tool calls return `isError: true` with the text
`Error executing tool <name>: {"error": {...}}`. The JSON contains `kind` (for example
`not_authenticated`, `permission`, `api_disabled`, `not_found`, `invalid_argument`,
`quota_exhausted`, `rate_limited`, `unavailable`, `timeout`), `message`, `retryable`,
`http_status` and `hint`. Messages never contain credentials.
