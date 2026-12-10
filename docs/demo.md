# Demo mode

Try every tool without a Google account, API setup or login.

```bash
uvx taglinc-ga4-mcp==0.1.0 --demo
```

Or set `TAGLINC_GA4_DEMO=1` in your MCP client's server config:

```json
{
  "mcpServers": {
    "taglinc-ga4-demo": {
      "command": "uvx",
      "args": ["taglinc-ga4-mcp==0.1.0", "--demo"]
    }
  }
}
```

## What you get

- A demo account **TagLinc Demo Account** (`accounts/100000`) with one property, **TagLinc Demo
  Shop** (`properties/200000`, EUR, Europe/Berlin). It's used automatically as the default
  property.
- Synthetic but consistent data:
  - Rows add up to totals, and engaged sessions never exceed sessions.
  - Revenue equals purchases × average order value.
  - Every calendar day has a fixed session volume, made of a gentle upward trend (about +4.6%
    a month), quieter weekends and small daily noise. So comparisons show realistic small
    changes.
- The same dates always give the same numbers, in every tool and wherever they appear in a
  request. Results are reproducible.
- Rates (engagement rate, pages per session, conversion rate) are constant in demo data, so
  don't read trends into them.
- Realistic dimensions: countries, devices, channels, source/medium, campaigns, landing
  pages, events, items, dates, and a custom dimension `customEvent:plan_type`.
- GA4-style errors: unknown metrics return `invalid_argument`, and any other property returns
  `not_found`.

Every report and diagnostics result starts with the note `DEMO DATA: …`, and the server tells
the agent that results are demo data.

## Writes in demo mode

If you enable write groups (e.g. `TAGLINC_GA4_CAPABILITIES=read,analyze,create,update,delete`),
you can try the full preview → confirmation token → apply flow. Changes stay in the server's
memory, are lost when it stops, and never reach Google. Demo writes aren't recorded in your
real audit log.

## How it works

Demo mode replaces only the two Google API clients with in-memory backends that return the
same message types as the official libraries. Everything else, from input validation to
paging, output shaping, error mapping and write safety, is exactly the code that runs with a
real account. So demo mode is also a good way to test an MCP client's integration.
