# Perplexity web provider

Switchroom uses the Perplexity web provider that Hermes itself bundles (`plugins/web/perplexity` in the Agent image). The Fleet image keeps it and ships no copy of its own; deployments must not mount anything over `/opt/hermes/plugins/web/perplexity`.

The provider is unavailable unless the runtime receives `PERPLEXITY_API_KEY` through its secret-management boundary. The image contains no API key, secret reference, profile binding, or deployment routing.

Select it with the Hermes configuration key:

```yaml
web:
  search_backend: perplexity
```

Hermes' provider does both capabilities:

- `web_search` calls the Perplexity Search API with `search_context_size: low`, so each hit carries a description-length snippet rather than a multi-kilobyte page excerpt.
- `web_extract` returns query-relevant page snippets, not whole pages. It is used only when extraction resolves to Perplexity: `web.extract_backend: perplexity`, or `web.backend: perplexity`, or no web backend configured at all with the key present (Hermes then autodetects Perplexity for both). Pin `web.extract_backend` to another provider when you need full-page text.

Errors from Perplexity (invalid key, rate limit) reach the model verbatim. Hermes' provider also has a managed Nous route that is used only when no key is set and the Nous Tool Gateway is selected; the starter keeps that gateway unreachable.

Official API documentation: <https://docs.perplexity.ai/api-reference/search-post>
