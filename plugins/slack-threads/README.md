# slack-threads

Slack thread hygiene for stock Hermes, through public plugin seams only. Off unless enabled.

- **Old thread roots stay answered once.** Slack re-emits `message_changed` for a thread parent
  every time a reply lands, with the root's text unchanged. After a restart Core no longer
  remembers the root, so it would come back as a new turn. A Bolt middleware
  (`register_platform_handler("slack", ...)`) acknowledges and drops those events. A real edit
  of the root still reaches the agent.
- **Thread participation per channel.** Set
  `plugins.config.slack-threads.thread_participation_channels` to a list of channel ids and
  turn the agent's `platforms.slack.strict_mention` and `thread_require_mention` off. In those
  channels Core's own wake rules decide whether an un-mentioned thread reply is for the agent
  (it posted the root, was mentioned in the thread, or has a session there). In every other
  channel a thread reply still needs an @-mention (`pre_gateway_dispatch` skips it). Leave the
  key unset to keep Core's behaviour.

```yaml
plugins:
  enabled: [slack-threads]
  config:
    slack-threads:
      thread_participation_channels: [C0123456789]
```
