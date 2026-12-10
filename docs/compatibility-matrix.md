# Compatibility matrix

A status is changed only after a recorded test: client name and version, OS, transport,
protocol version, date, and the steps run.

| Status | Meaning |
|---|---|
| VERIFIED | Installed, connected, tools listed and called successfully; evidence recorded below |
| PARTIALLY VERIFIED | Connected, but some flow untested or failing; details in notes |
| NOT VERIFIED | Not tested yet |
| NOT SUPPORTED | The client can't run this server in this mode (e.g. no STDIO support) |

| Client | Transport | Status | Evidence |
|---|---|---|---|
| MCP Python SDK client (automated tests) | STDIO | Automated protocol tests pass (2026-07-28 and legacy handshake); not a user-facing client | `tests/protocol/` |
| MCP Python SDK client, real Google APIs | in-process | Real OAuth login and all 20 read/analyze tools against a live GA4 property; not a user-facing client | [Test 3](#test-3--real-google-apis-2026-12-10) |
| Claude Desktop (Chat) | STDIO | VERIFIED: tool calls in demo mode and with a real Google login (read/analyze); write flow in demo mode with TagLinc's approval dialog (Claude Desktop has no MCP elicitation). Writes against a real property not yet tried | [Test 1](#test-1--claude-desktop-chat-2026-12-10), [Test 4](#test-4--claude-desktop-chat-real-google-data-2026-12-10), [Test 8](#test-8--claude-desktop-chat-write-flow-2026-12-10) |
| Claude Code (Code tab of the Claude desktop app) | STDIO | PARTIALLY VERIFIED: tools listed and called in demo mode; `claude` CLI and real Google login not yet tested | [Test 2](#test-2--claude-desktop-code-tab-2026-12-10) |
| OpenAI Codex CLI | STDIO | NOT VERIFIED | — |
| ChatGPT (developer mode) | Remote HTTPS (self-hosted) | NOT VERIFIED (HTTP + OAuth mode is implemented and tested automatically; needs the user's own IdP and HTTPS host) | — |
| Gemini CLI | STDIO | PARTIALLY VERIFIED: server starts and connects (`gemini mcp list`); tool calls not tested because personal-account Google sign-in is no longer supported by Gemini CLI | [Test 6](#test-6--gemini-cli-2026-12-10) |
| Antigravity (desktop app) | STDIO | PARTIALLY VERIFIED: installed via `install-config`, tools discovered and called with real Google data (read/analyze); write and elicitation flows not tested | [Test 7](#test-7--antigravity-2026-12-10) |
| Cursor | STDIO | NOT VERIFIED | — |
| VS Code | STDIO | NOT VERIFIED | — |
| Windsurf | STDIO | NOT VERIFIED | — |
| Cline | STDIO | NOT VERIFIED | — |
| Roo Code | STDIO | NOT VERIFIED | — |
| Continue | STDIO | NOT VERIFIED | — |
| MCP Inspector (CLI mode) | STDIO | VERIFIED: tools/resources/prompts listing, strict schema check with no warnings, tool calls, error cases, write previews, real Google data | [Test 5](#test-5--mcp-inspector-cli-2026-12-10) |

## Test records

### Test 1 — Claude Desktop (Chat), 2026-12-10

| Field | Value |
|---|---|
| Client | Claude desktop app 18.57950.1, Chat |
| OS | macOS (Apple silicon) |
| Server | taglinc-ga4-mcp 0.1.0.dev0, demo mode, STDIO |
| Install | `taglinc-ga4-mcp install-config --client claude-desktop --name taglinc-ga4-demo --launcher local --env TAGLINC_GA4_DEMO=1`. Absolute command path; existing servers kept; backup written |
| Protocol | Negotiated `2025-11-25` (Claude's log: "negotiated protocol version: 2025-11-25") |
| Result | Claude's log: "Connected to taglinc-ga4-demo (20 tools)". In chat, `ga4_overview` and `ga4_compare_periods` returned demo data, and Claude labelled it as demo data from the tool notes |
| Issue found | October totals differed between the two tools (37,200 vs 33,480): the demo backend scaled the second date range of a request by 0.9. Fixed in the demo backend, with a regression test. Real GA4 calls were never affected |
| Re-test after fix | After restarting the app: `ga4_overview` and `ga4_compare_periods` both returned October = 49,940 sessions, with every October metric identical; November = 49,687 (−0.51%). Claude correctly flagged the demo label, the 30- vs 31-day difference and the absence of sampling |
| Not covered | Real Google login, write tools, elicitation, MCPB bundle |

### Test 2 — Claude desktop Code tab, 2026-12-10

Same app and config as Test 1. The Code tab loaded the server's 20 tools, and
`ga4_server_info` returned the expected structured result (demo mode, read/analyze, no stored
credential).

### Test 3 — real Google APIs, 2026-12-10

Not a client test: it checks the server against the live Google Analytics Data and Admin
APIs. macOS (arm64), Python 3.12, `mcp` 2.3.0, in-process MCP client. The property and its
numbers are not recorded here because they belong to a private account.

1. `auth login` with a Desktop OAuth client (Testing publishing status, test user added),
   loopback redirect, `analytics.readonly` scope. Credential stored in the macOS Keychain.
2. `doctor --online`: token refresh OK.
3. `ga4_list_accounts`: 10 accounts and 21 properties in one page.
4. On one property: every read and analyze tool (property, data streams, custom
   definitions, key events, Google Ads links, metadata, overview with comparison, traffic
   acquisition by channel and source/medium, landing pages, events, key events, ecommerce
   totals and by item, realtime, compatibility, period comparison, custom report with
   ordering and a filter, diagnostics). All succeeded, each in 1–3 s (diagnostics 7.7 s).
5. Consistency checks passed: channel rows sum to the report totals; engaged sessions ≤
   sessions; purchase revenue matches item revenue; the period comparison matches the
   overview; quota and data-quality fields are present; time zone and currency are returned.
6. An invalid metric name returned a structured `invalid_argument` error (HTTP 400) with
   Google's suggestion, and no retry.

Found and fixed: `ga4_check_compatibility` returned GA4's full field list (about 175 KB on
this property). It now returns a compact summary (under 3 KB), re-tested live.

### Test 4 — Claude Desktop (Chat), real Google data, 2026-12-10

Same machine as Test 1. A second config entry runs the server without demo mode, with the
Keychain credential from Test 3 and a default property set by
`TAGLINC_GA4_DEFAULT_PROPERTY`. Capabilities: read, analyze.

Asked in Bengali for a 28-day traffic overview and top channels. Claude Desktop called the
overview and traffic-acquisition tools and answered with a comparison table and a channel
table. Every value was checked against a direct API call made minutes later: sessions,
engaged sessions, revenue and all channel rows matched; users, new users and page views
differed by 1–3, which is GA4 still processing the most recent day. Percentages and channel
shares recomputed from the raw values matched.

### Test 5 — MCP Inspector (CLI), 2026-12-10

`@modelcontextprotocol/inspector` 2.18.0, `--cli` mode, Node 26.13, macOS arm64, STDIO.
The browser UI was not used.

1. `tools/list`: 20 tools by default, 27 with write capabilities enabled. Every tool has an
   `outputSchema`. Read/analyze tools carry `readOnlyHint`; deleting, archiving and the
   retention change carry `destructiveHint`. `resources/list` and `prompts/list` return
   empty lists.
2. `tools/list --strict` (schema portability): one warning at first. `ga4_compare_periods`
   declared `calculated` as a list of anything. Fixed by typing it as `CalculatedMetric`;
   the re-run reported no errors and no warnings.
3. `tools/call` in demo mode: server info, overview with comparison, period comparison, and a
   custom report with a numeric `property_id` all succeeded.
4. Error cases, each a structured error with no crash: an invalid metric name, an unknown
   filter key, `limit=0`, an unknown tool, and a write tool while writes are disabled.
5. Writes (demo mode, write capabilities on): creating a key event returned a preview with
   the change, warnings, an expiring token and next-step text, and nothing was applied.
   Reusing that token in a new server process was refused. The retention change preview
   included the data-loss warning. Applying a change needs an elicitation-capable client,
   which Inspector CLI isn't; that path is covered by `tests/`.
6. Real data (no demo mode): diagnostics and traffic acquisition on a live property
   succeeded, with no demo note.

### Test 6 — Gemini CLI, 2026-12-10

Gemini CLI 0.73.0 (npm `@google/gemini-cli`), Node 26.13, macOS arm64, STDIO.

1. `taglinc-ga4-mcp install-config --client gemini --scope user` created
   `~/.gemini/settings.json` (no previous file).
2. `gemini mcp list` in an untrusted folder: server listed as Disabled. Gemini CLI starts no
   MCP servers, including user-level ones, until the folder is trusted.
3. After the user trusted a dedicated empty folder: `gemini mcp list` reported
   `taglinc-ga4 … (stdio) - Connected`.
4. Sign in with Google (personal account) failed in Gemini CLI: "This client is no longer
   supported for Gemini Code Assist for individuals… migrate to the Antigravity suite". The
   browser step itself succeeded. Tool calls therefore weren't tested; they would need a
   Gemini API key or Vertex AI.

Found and fixed: `install-config --launcher local` failed when run from an unactivated
virtual environment, because it only searched PATH. It now also uses the command next to the
running Python.

### Test 7 — Antigravity, 2026-12-10

Antigravity desktop app 2.39.0 (auto-updated from 2.37.0 during the test), macOS arm64,
STDIO. Signed in with a personal Google account.

1. `taglinc-ga4-mcp install-config --client antigravity --scope user` wrote
   `~/.gemini/config/mcp_config.json`. The existing file was empty (0 bytes); it was backed
   up and treated as an empty config.
2. After a restart, Antigravity started the server and stored all 20 tool definitions and the
   server instructions under `~/.gemini/antigravity/mcp/taglinc-ga4/`. The server did not yet
   appear on the tool-permission page before its first use.
3. Asked in Bengali for 28-day sessions, users and the top 3 channels. The agent called
   `ga4_list_accounts`, `ga4_overview` and `ga4_traffic_acquisition` after the user
   approved them.
4. Every value in the answer (sessions, total and new users, and sessions and users for the
   top three channels) matched a direct API call made right after.

### Test 8 — Claude Desktop (Chat), write flow, 2026-12-10

Demo mode with `TAGLINC_GA4_CAPABILITIES=read,analyze,create,update,delete`.

**First run (before the fix).** Creating a key event: Claude Desktop called the tool for a
preview and then, in the same turn, called it again with the token. The change was applied
without asking the user. The result showed `human_confirmation: not_requested`: Claude
Desktop doesn't declare MCP elicitation, so the server couldn't ask the person. Declining a
retention change in chat worked, and a retention change the user explicitly approved was
applied.

**Fix.** Every change now needs a person's approval outside the chat: elicitation, or a native
Approve/Cancel dialog shown by the server. Preview text tells the agent to end its turn.

**Second run (after the fix).**
1. Creating a key event: Claude showed the preview and stopped. It treated neither a request
   that also said "I approve" nor a vague "try again" as approval of a preview it hadn't shown
   yet, and asked again.
2. After the user approved in chat, the native dialog appeared. **Approve** applied the change
   (`newsletter_signup` created).
3. For a second key event, the user approved in chat and pressed **Cancel** in the dialog.
   Nothing was created; the key-event list confirmed it.
