# onepassword-connect

A browser-vault login backend for profiles whose 1Password access is a
[1Password Connect](https://developer.1password.com/docs/connect/) server. Hermes'
built-in `onepassword` backend drives the `op` CLI, which needs a master password or a
service account and refuses `op item list` against Connect. This plugin reads the
Connect REST API instead (GET only), so `browser_vault` lists and fills those logins
headless.

## Turn it on

The profile's secrets hold `OP_CONNECT_HOST` (an `http(s)` URL) and `OP_CONNECT_TOKEN`.
Then, in the profile's config:

```yaml
plugins:
  enabled: [onepassword-connect]
vault:
  onepassword:
    enabled: false        # the built-in op CLI backend cannot read Connect
  op_connect:
    enabled: true
    vaults: [agent-vault]  # names or ids; [] = every vault the token can see
```

Hermes runs login backends in-process only (`register_login_backend` is refused in the
plugin host). Mount the plugin under the image's bundled plugin directory
(`/opt/hermes/plugins/onepassword-connect`), which stays in-process under
`plugins.isolation: host`, or run the profile with `plugins.isolation: in_process`.

Handles are `op_connect:<item id>`. A listed vault name that matches no vault, or more
than one, fails closed.

## What it guarantees

- Only `LOGIN` items of the selected vaults are listed, and only ones saved for a website.
  A schemeless website (`example.com/login`) reads as `https://`.
- A fill or code read is only for an item this profile's latest listing returned, and the
  item must still be a login saved for every website it was listed with. It reads the
  login's own `PASSWORD`-purpose field, never another concealed field.
- One-time codes come from the first usable OTP field (its seed, else Connect's own code).
- The bearer token goes only in the request header: never through a proxy, never to a
  redirect target, never into an error, log line or tool result.
- Hermes wraps the backend: it sees one handle at a time and nothing else, and its errors
  reach the agent as fixed text. The specific reason is logged as a warning.
