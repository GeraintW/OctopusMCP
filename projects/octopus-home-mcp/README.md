# octopus-home-mcp

A small, read-only MCP server that lets Claude answer questions about your own Octopus Energy electricity and gas:
what you used, what it cost, what a different tariff would have cost, and the cheapest time to charge an EV.

It cannot change anything on your account. It only reads.

## Tools

| Tool | What it answers |
|---|---|
| `account_summary` | Which meters and tariffs are on the account (meter numbers masked) |
| `usage` | kWh used between two dates, by day or month, for electricity or gas |
| `cost` | Estimated cost of what you actually used, including standing charge |
| `compare_tariff` | The same usage priced on another published tariff |
| `list_tariffs` | Current household tariffs with the code for your region |
| `cheapest_charging_window` | Cheapest block of hours in the next day on your current tariff |

Costs are estimates from half-hourly smart meter readings and published rates. They will not match a bill to the penny.
Only single-rate tariffs are supported (not Economy 7 style day/night meters).

## Set up

1. Get your API key and account number from the Octopus developer page in your online account.
2. Install: `pip install -e .` (needs Python 3.10+).
3. Add it to Claude Desktop's MCP config, keeping the key in the config's `env` block, not in the code:

```json
{
  "mcpServers": {
    "octopus-home": {
      "command": "python",
      "args": ["-m", "octopus_home_mcp"],
      "env": {
        "OCTOPUS_API_KEY": "sk_live_...",
        "OCTOPUS_ACCOUNT_NUMBER": "A-XXXXXXXX"
      }
    }
  }
}
```

4. Ask Claude: "What did electricity cost me last month?" or "Would Intelligent Octopus Go have been cheaper over the last 90 days?"

## Test

`pip install -e .[dev] && pytest`. The tests use a fake Octopus API, so they need no key and touch no real data.

## Safety notes

- The API key is read from the environment and is never logged or included in error messages.
- Pagination links are only followed if they point at the Octopus API, so the key cannot be sent elsewhere.
- Do not publish real usage data. Use made-up numbers for any public demo.
