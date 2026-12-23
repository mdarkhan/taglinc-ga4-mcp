# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Documentation
- `AGENTS.md` with commands, layout, safety invariants and untrusted-content rules for AI
  coding agents, plus a `CLAUDE.md` that imports it.

### Added
- TagLinc icon in MCP `serverInfo.icons` (embedded data URI, no network request) and in the
  MCPB bundle; TagLinc logo in the README.

### Fixed
- In HTTP mode, uvicorn's access log went to stdout; all uvicorn logs now go to stderr.
- **Security:** a write could be applied with only the AI agent's confirmation. Claude Desktop
  applied a new key event right after the preview without asking the user, because the
  confirmation token is returned to the agent and Claude Desktop doesn't support MCP
  elicitation. Now every change needs a person's approval outside the chat: the client's
  elicitation form, or else a native Approve/Cancel dialog (macOS, Windows, Linux) shown by
  the server. If neither is possible the change is refused, unless the user sets
  `TAGLINC_GA4_WRITE_APPROVAL=agent`. Create tools now also ask through elicitation (before,
  only deletions and retention changes did). Preview text and the token's description now
  tell the agent to end its turn and wait for the user. `human_confirmation` values are now
  `elicitation`, `dialog` or `agent_only`.
- `install-config --launcher local` now finds the command next to the running Python when
  it isn't on PATH (an unactivated virtual environment). Found while setting up Gemini CLI.
- `ga4_compare_periods`: the `calculated` field's output schema accepted any value. It now
  declares `CalculatedMetric` (name, value, formula, inputs). Found by MCP Inspector's
  strict schema check.
- Report inputs (date ranges, filters, ordering) now reject unknown keys. Before, a filter
  with a wrong key such as `"negate": true` (the field is `exclude`) was silently ignored and
  returned the opposite rows without any error. Found in a live session.
- `property_id` now accepts a JSON number (`123456789`) as well as a string. Claude Code sent
  the ID as a number in a live session and every call failed validation.
- `ga4_check_compatibility` returned GA4's complete per-property field list (about 175 KB on
  a real property), which is too large for an AI agent's context. It now returns whether the
  requested fields work together, each requested field's status (`UNKNOWN` if GA4 doesn't
  know the name), and up to 50 names of other incompatible dimensions and metrics. Found in
  the live API test.
- Demo mode: the same date range returned different totals depending on its position in a
  request, because the second range was scaled by 0.9. Example: October in `ga4_overview`
  vs `ga4_compare_periods`. Daily rows also didn't add up exactly to the period total. Each
  calendar day now has one fixed volume (trend, weekday pattern and noise), so numbers are
  identical in every tool and position. Found while testing in Claude Desktop. Real GA4 data
  was never affected.

### Added
- `install-config --client antigravity`: writes `~/.gemini/config/mcp_config.json` (or
  `.agents/mcp_config.json` with `--scope project`). Handles the empty file Antigravity
  creates on install.

### Verified — milestone GA4-9 (client testing, in progress)
- Claude Desktop (Chat) and the Claude desktop Code tab: connection, 20 tools, and tool calls
  in demo mode. See `docs/compatibility-matrix.md`.
- Real Google APIs: OAuth login, token refresh, and every read/analyze tool against a live
  GA4 property, including error mapping for an invalid metric.
- Claude Desktop (Chat) write flow in demo mode: preview, approval in chat, native dialog
  Approve and Cancel.
- Antigravity 2.39.0: install, tool discovery and real-data tool calls, values checked
  against the API.
- Gemini CLI 0.73.0: connection only (sign-in for personal accounts is no longer supported
  by Gemini CLI).
- MCP Inspector 2.18.0 (CLI): listing, strict schema check, tool calls, error cases,
  write previews and real data.
- Claude Desktop (Chat) with real Google data: read/analyze tool calls, values checked
  against the API.

### Added — milestone GA4-8 (packaging and installation)
- `install-config --client <name>` for Claude Desktop, Claude Code (project), Codex, Gemini
  CLI, Cursor, VS Code, Windsurf, Roo Code and Continue:
  - Writes the client's own format.
  - Backs up first, shows a diff and asks before replacing an entry.
  - Refuses unparseable files, appends to TOML only, and writes atomically.
  - `--dry-run` and `--print` show the change without writing.
  - Rejects secret-looking settings.
  - Cline and Claude Code (user scope) get printed instructions.
- Full README and `docs/installation.md` (all clients, PATH and first-start tips, install
  options, release verification).
- MCP Registry `server.json` (`io.github.mdarkhan/taglinc-ga4-mcp`, schema 2025-12-11,
  validated) and the `mcp-name` marker in the README.
- Optional MCPB bundle manifest (manifest 0.4, `uv` server type, validated with the official
  `mcpb` CLI). Experimental and not yet verified in Claude Desktop.
- `scripts/install.sh` and `scripts/install.ps1`: interactive, print each step, and ask
  before installing `uv`.
- Release workflow:
  - Checks version consistency.
  - Builds the wheel, sdist and `.mcpb`, with `SHA256SUMS` and build-provenance
    attestations.
  - Creates a draft GitHub release.
  - Publishes to PyPI/TestPyPI (Trusted Publishing, approval-gated) and then the MCP Registry
    (GitHub OIDC).
- CI `distribution` job and tests for metadata consistency and doc snippets.
- `docs/releasing.md`.

### Added — milestone GA4-7 (optional Streamable HTTP transport)
- `serve --transport http` with `--host/--port/--path`, built on the official SDK's
  Streamable HTTP app and served by uvicorn.
- Safe defaults:
  - Binds to loopback; other addresses need `--allow-remote`.
  - Authentication is on by default.
  - `--auth none` is refused off-loopback and whenever Google credentials are configured
    (except demo).
  - Host/Origin checks (DNS-rebinding protection), with `--allowed-host`/`--allowed-origin`.
- Bearer mode: `http-token create|delete` (token in the OS keyring or
  `TAGLINC_GA4_HTTP_TOKEN`), constant-time comparison, `401` with `WWW-Authenticate`.
- OAuth 2.1 resource-server mode for clients such as ChatGPT:
  - Protected Resource Metadata.
  - JWT verification against the user's own IdP: JWKS discovery, `iss`/`aud`/`exp`, required
    scopes, and only asymmetric algorithms.
- Explicit dependencies: `uvicorn`, `starlette`, `pyjwt[crypto]`.
- `docs/http-self-hosting.md`.

### Changed
- `serve --transport http` used to exit with "not available yet"; without a token it now
  explains how to create one.

### Added — milestone GA4-6 (demo mode)
- `--demo` flag and `TAGLINC_GA4_DEMO=1`: every tool works offline with no Google account.
- In-memory demo Admin and Data backends that return the official proto message types, so
  all validation, paging, shaping, error mapping and write safety code runs unchanged.
- Deterministic, internally consistent synthetic data: a demo account and property (used as
  the default property), filters, ordering, paging, totals, multiple date ranges, realtime
  and metadata.
- GA4-style errors for unknown metrics and dimensions (`invalid_argument`) and unknown
  properties (`not_found`).
- Demo results are labelled (`DEMO DATA` note, server instructions). Demo writes change only
  in-memory state and skip the real audit log.
- `docs/demo.md`.

### Added — milestone GA4-5 (write tools and safety)
- Opt-in write tools, registered only for enabled groups:
  - create: `ga4_create_custom_dimension`, `ga4_create_custom_metric`, `ga4_create_key_event`
  - update: `ga4_update_data_retention`
  - delete: `ga4_archive_custom_dimension`, `ga4_archive_custom_metric`,
    `ga4_delete_key_event`
- Preview-first flow with single-use HMAC confirmation tokens. Tokens are bound to the exact
  parameters, expire after 10 minutes and are never persisted.
- `acknowledge_risk=true` is required for deletions, archiving and retention reductions.
- Human approval through MCP elicitation for risky actions, implemented with an SDK resolver,
  so it works on both the 2026-07-28 protocol and older ones. The result reports when the
  client doesn't support it.
- Append-only owner-only audit log (`<config dir>/audit.log`). The change is blocked if the
  log can't be written.
- Writes are never retried automatically. Timeouts tell the user to check the state first.
- Write tools refuse to run when the stored login lacks the `analytics.edit` scope.
- Checks run again on apply: duplicates, no-op changes, key events that can't be deleted, and
  resource IDs belonging to another property.
- `docs/security.md`. `docs/tools.md` now documents the write tools.

### Added — milestone GA4-4 (MCP tools)
- READ tools: `ga4_list_accounts`, `ga4_list_properties`, `ga4_get_property`,
  `ga4_list_data_streams`, `ga4_list_custom_definitions`, `ga4_list_key_events`,
  `ga4_list_google_ads_links`, `ga4_get_metadata`.
- ANALYZE tools: `ga4_run_report`, `ga4_realtime_report`, `ga4_check_compatibility`,
  `ga4_overview`, `ga4_landing_pages`, `ga4_traffic_acquisition`, `ga4_event_report`,
  `ga4_key_event_report`, `ga4_ecommerce_report`, `ga4_compare_periods`,
  `ga4_property_diagnostics`.
- Report envelope that separates `observed` GA4 values, `calculated` values (with formula and
  inputs; `null` plus a note instead of invented numbers) and `data_quality`
  (sampling/thresholding), and includes quota and paging info.
- Validated inputs: API field names, dates (`YYYY-MM-DD`, `today`, `yesterday`, `NdaysAgo`),
  filters, ordering and limits. The previous period is derived automatically.
- Tools are registered only for enabled capability groups. All are annotated read-only.
- API calls run in worker threads. Failures return structured, secret-free error JSON with a
  hint.
- `docs/tools.md` tool reference.

### Added — milestone GA4-3 (API layer)
- `Ga4Client` over the official GA4 Data API (`v1beta`) and Admin API (`v1beta`) clients,
  created lazily from the stored credentials.
- Admin list calls fetch one page per request, so `next_page_token` always resumes exactly where
  results stopped. Covers account summaries, properties, data streams, custom dimensions and
  metrics, key events and Google Ads links.
- `run_report` follows offset/limit pages (10,000 rows per call) up to `max_rows`, and reports
  `row_count`, `truncated` and `next_offset`. Property quota is always requested.
- Batch (max 5), pivot and realtime reports, metadata, compatibility checks and data retention
  settings.
- One normalized `Ga4ApiError` with 11 kinds (e.g. `api_disabled`, `quota_exhausted`,
  `rate_limited`), a retryable flag, the HTTP status and a hint. Messages are redacted and capped.
- Retries with exponential backoff and jitter for retryable errors only. The client libraries'
  own retries are disabled, so calls aren't retried twice over.
- Property and account IDs are validated before any API call.

### Added — milestone GA4-2 (authentication)
- `auth login` with three methods: a Google "Desktop app" OAuth client (loopback redirect on
  127.0.0.1, PKCE, offline access), Application Default Credentials, or a service-account key.
- Credentials stored in the OS keyring. An opt-in owner-only (0600) file store is available
  for headless machines.
- Named profiles (`--profile`, `TAGLINC_GA4_PROFILE`) and `auth list`.
- Least-privilege scopes: `analytics.readonly`, plus `analytics.edit` only when write groups
  are enabled. `auth status` reports `needs_reauth` when more scopes are needed.
- `auth status [--online] [--json]`, `auth logout`, and `auth revoke` (revokes at Google, then
  deletes locally; asks for confirmation).
- `doctor --online` refreshes the credential once and explains `invalid_grant`, including the
  7-day expiry of tokens from Google apps in "Testing" status.
- `ga4_server_info` reports non-secret auth status.
- Re-running `auth login` never replaces an existing credential without confirmation or `--force`.
- Docs: `docs/oauth-setup.md`, `docs/troubleshooting.md`.
- Canary-based tests that check secrets never reach CLI output, errors, the profile index or
  MCP tool results.

### Added — milestone GA4-1 (scaffold)
- Project scaffold (milestone GA4-1): package, `taglinc-ga4-mcp` CLI, STDIO MCP server
  built on the official MCP Python SDK 2.x.
- `ga4_server_info` read-only diagnostic tool with structured output.
- Environment-based settings with capability groups (`read,analyze` by default).
- stderr-only logging with credential redaction.
- Unit tests and STDIO protocol tests (2026-07-28 and legacy handshake modes).
- CI workflow (lint, types, tests on Linux/macOS/Windows × Python 3.11–3.13, wheel install
  check) and CodeQL.
