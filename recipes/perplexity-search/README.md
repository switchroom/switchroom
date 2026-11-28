# Perplexity search (opt-in)

Adds the reviewed `web-search` default: Hermes' `web_search` tool uses the
search-only Perplexity provider ([docs/perplexity.md](../../docs/perplexity.md))
with your own Perplexity API key. The starter leaves it off; without it Hermes
keeps its own web backend.

## Turn it on

One line in your overlay's `fleet-config/defaults.yaml`:

```yaml
recipes: [perplexity-search]
```

Set `PERPLEXITY_API_KEY` in each agent's env file (or map it in 1Password),
never in git, and re-render. The setup check then reports `web-search: on`.

## What it does and does not do

- **No key, off.** Without `PERPLEXITY_API_KEY` the default is rendered off
  and the setup check says so.
- **Search only.** Perplexity does not extract pages; set `web.extract_backend`
  in an agent's own values if you need extraction.
- **One line per agent to opt out.** `web-search: false` under `defaults:` in
  `fleet-config/agents/<name>.yaml`.
- **Billing.** The key is yours; Perplexity bills its API to it.

Remove `perplexity-search` from `recipes:` and re-render to turn it off.
