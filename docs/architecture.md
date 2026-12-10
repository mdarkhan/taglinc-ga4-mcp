# Architecture

TagLinc GA4 MCP is a local-first [Model Context Protocol](https://modelcontextprotocol.io)
server built on the official MCP Python SDK (2.x). It runs as a subprocess of your MCP client
and talks to it over STDIO. An optional Streamable HTTP transport is planned (milestone GA4-7).

## Layers

```
transport/   STDIO (default) · Streamable HTTP: bearer / OAuth RS     (done, GA4-7)
server.py    MCPServer factory; registers tools per enabled capability group
tools/       thin wrappers: validate → call service → shape structured output   (done, GA4-4)
safety/      capability gating · preview/confirm tokens · audit log             (done, GA4-5)
services/    reports, metadata, comparisons, diagnostics, metric math           (done, GA4-4)
api/         Data API / Admin API wrappers · pagination · retries · quotas      (done, GA4-3)
auth/        OAuth loopback + PKCE · ADC · service accounts · OS keyring        (done, GA4-2)
demo/        in-memory stand-ins for the two Google API clients (--demo)       (done, GA4-6)
config.py    environment settings (non-secret)
_logging.py  stderr-only logging with credential redaction
```

## Rules

- **STDOUT carries only MCP JSON-RPC messages.** All logs go to stderr. A protocol test
  checks this on every CI run.
- **Capability groups.** `read` and `analyze` are on by default. `create`, `update` and
  `delete` must be enabled with `TAGLINC_GA4_CAPABILITIES`. Tools from disabled groups are
  never registered, so the client can't see them.
- **Structured output.** Each tool declares an output schema and returns structured content
  plus a text rendering for clients that only read text.
- **Protocol versions.** Targets MCP `2026-07-28` (stateless core) and still accepts the
  older initialize handshake. Both modes are tested. The server doesn't rely on the
  deprecated Roots, Sampling or protocol-level Logging features.
- **No secrets in config.** Credentials live in the OS keyring (GA4-2), never in environment
  variables or client config files.
