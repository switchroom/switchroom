# slack-thread-root

When a reply lands in a Slack thread, Slack re-sends the thread's first message as
`message_changed` with a new reply count. Hermes remembers handled messages only in memory, so
after a restart it can answer that old message a second time. This plugin drops the re-sent message
with a Slack Bolt middleware. A real edit of the first message is still delivered.

```yaml
plugins:
  enabled:
    - slack-thread-root
```

Each dropped message is logged at info level as `slack-thread-root: ignored a re-sent thread root`.

It uses `ctx.register_platform_handler("slack", ...)`, which `hermes_sdk` does not offer, so it is
listed under `sdk_gap` in `scripts/check-plugins.json`. Remove it once Hermes does this itself.
