<p align="center">
  <a href="https://taglinc.com"><img src="https://raw.githubusercontent.com/mdarkhan/taglinc-ga4-mcp/main/assets/taglinc-logo.png" alt="TagLinc" width="360"></a>
</p>

# TagLinc GA4 MCP

<!-- mcp-name: io.github.mdarkhan/taglinc-ga4-mcp -->

Open-source [Model Context Protocol](https://modelcontextprotocol.io) server for
**Google Analytics 4**, by [TagLinc](https://taglinc.com).

With it, any MCP-compatible AI assistant can explore your GA4 properties, run reports, compare
periods and audit your setup. You use your own Google login, and everything runs on your
machine.

> **Independent project.** Not affiliated with or endorsed by Google, Anthropic, OpenAI or any
> other vendor. "Google Analytics" is a trademark of Google LLC.

> **Status: pre-release (0.1.0.dev).** Not yet published on PyPI. Install commands with a
> version number below work once 0.1.0 is released. Until then, see
> [Installing a development build](docs/installation.md#development-build).

## What it does

| Group | Default | Examples |
|---|---|---|
| **read** | on | List accounts and properties, data streams, custom dimensions/metrics, key events, Ads links, available fields |
| **analyze** | on | Any report, realtime, overview, landing pages, traffic acquisition, events, key events, ecommerce, period comparison, property health check |
| create / update / delete | **off** | Create custom dimensions/metrics or key events, change data retention, archive definitions. Every change shows a preview first and needs your confirmation |

Things you can ask:

- *"How did traffic and engagement change this month compared with last month?"*
- *"Which landing pages bring the most key events?"*
- *"Break down revenue by channel for the last 28 days."*
- *"Is my GA4 property set up correctly?"*
- *"Which events fired most yesterday?"*

Reports keep **observed** GA4 values, **calculated** metrics (each with its formula) and
**data quality** flags (sampling, thresholds) apart, and never invent missing numbers. See the
[tools reference](docs/tools.md).

## Quick start

1. **Install [uv](https://docs.astral.sh/uv/getting-started/installation/)**. It installs a
   suitable Python for you.
2. **Try it without a Google account:**

   ```bash
   uvx taglinc-ga4-mcp==0.1.0 --demo doctor
   ```

3. **Add it to your AI client.** Pick yours:

   | Client | Setup |
   |---|---|
   | Claude Desktop | [guide](docs/installation.md#claude-desktop) · `taglinc-ga4-mcp install-config --client claude-desktop` |
   | Claude Code | [guide](docs/installation.md#claude-code) · `claude mcp add …` |
   | OpenAI Codex CLI | [guide](docs/installation.md#openai-codex-cli) · `codex mcp add …` |
   | Gemini CLI | [guide](docs/installation.md#gemini-cli) · `gemini mcp add …` |
   | Antigravity | [guide](docs/installation.md#antigravity) · `taglinc-ga4-mcp install-config --client antigravity` |
   | Cursor | [guide](docs/installation.md#cursor) |
   | VS Code | [guide](docs/installation.md#vs-code) |
   | Windsurf | [guide](docs/installation.md#windsurf) |
   | Cline | [guide](docs/installation.md#cline) |
   | Roo Code | [guide](docs/installation.md#roo-code) |
   | Continue | [guide](docs/installation.md#continue) |
   | ChatGPT (remote only) | [self-hosted HTTP + OAuth](docs/http-self-hosting.md) |
   | Any other MCP client | [generic](docs/installation.md#generic-mcp-client) |

   `taglinc-ga4-mcp install-config --client <name>` edits a client's config for you. It backs
   up the file, shows the change and asks before replacing anything. Add `--dry-run` to only
   see the change.

4. **Connect Google Analytics.** Uses your own free Google Cloud OAuth client; the
   [step-by-step guide](docs/oauth-setup.md) takes about 10 minutes.

   ```bash
   taglinc-ga4-mcp auth login --client-secrets ~/Downloads/client_secret_XXXX.json
   taglinc-ga4-mcp doctor --online
   ```

5. Restart your client and ask a question.

## Compatibility

Built on the official MCP specification (2026-07-28, with older clients supported) and the
official MCP Python SDK. No client-specific behaviour.

**Client status is tracked honestly in the [compatibility matrix](docs/compatibility-matrix.md).**
A client is marked VERIFIED only after a recorded test. Right now the automated protocol tests
pass, and no desktop client has been verified yet.

## Requirements and costs

- Python 3.11+ (installed automatically by `uv`), macOS, Windows or Linux.
- A Google account with access to a GA4 property.
- **No paid hosting or TagLinc account.** Everything runs locally.
- Google's API usage is free within GA4 quotas, which Google sets per property (GA4 360 has
  higher quotas). Each report shows its quota usage.
- Your AI client may require its own subscription.

## Security

- Read-only by default. Writes are opt-in, previewed and confirmed, with an audit log.
- Credentials stay in your OS keyring. They never go to TagLinc, into client config files,
  logs or tool output.
- Least-privilege scopes (`analytics.readonly`; `analytics.edit` only if you enable writes).
- `taglinc-ga4-mcp auth revoke` revokes access at Google.

Details: [security model](docs/security.md) · [reporting vulnerabilities](SECURITY.md).

## Documentation

- [Installation (all clients)](docs/installation.md)
- [Connecting Google (OAuth, ADC, service accounts)](docs/oauth-setup.md)
- [Tools reference](docs/tools.md)
- [Demo mode](docs/demo.md)
- [Security model](docs/security.md)
- [Optional HTTP / remote hosting](docs/http-self-hosting.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Architecture](docs/architecture.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## Limitations

- GA4 Data API and Admin API only. Explorations, audiences and BigQuery exports aren't
  covered yet.
- Diagnostics read configuration and reported data. They don't test tags on your live site.
- Attribution differs between GA4 and ad platforms, so don't add conversions up across tools.

## License

[MIT](LICENSE) © TagLinc · [taglinc.com](https://taglinc.com) ·
[github.com/mdarkhan](https://github.com/mdarkhan)
