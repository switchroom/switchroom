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
  channels an un-mentioned thread reply is kept only when the agent is part of the thread: it
  posted the root, was mentioned in the thread, or has a session there. These are Core's own wake
  rules. Core applies them itself in channels that need a mention; in a free-response channel,
  which Core would otherwise admit in full, the plugin calls them. In every other channel, and in
  every group DM, a thread reply still needs an @-mention.
- The Bolt middleware, bound to each Slack app's own adapter, drops a reply that names no bot user
  before Core does any work on it. That includes an edited reply and a command such as `!stop`,
  gated the way the fork's adapter gated them. Whatever it is unsure about goes to Core:
  - an agent with mention patterns (config or `SLACK_MENTION_PATTERNS`);
  - an unknown bot id.
  `pre_gateway_dispatch` then skips such a message unless Core marked it addressed
  (`reply_expected`). Some shares Core rebuilds itself, such as video, also reach Core first and
  are skipped there.
- Under `plugins.isolation: host`, Core refuses platform handlers. The plugin then logs a warning and keeps only
  the dispatch check, which is not enough. These get through: un-mentioned thread commands in unlisted channels
  and group DMs; un-mentioned replies (edits and commands too) in threads the agent is not part of, in listed
  free-response channels; and thread-root replays wherever Core would answer the root as a new message (a root
  that @-mentioned the agent, a 1:1 DM, a free-response channel). Use in-process isolation.
- Leave the key unset to keep Core's behaviour. An empty list means no channel participates. A
  value that is not a list or a string is logged and treated as an empty list. If the key is set
  while `strict_mention` or `thread_require_mention` is still on, a warning is logged, because
  Core then drops those replies first.

Needs in-process plugins: under host isolation Core does not support `register_platform_handler`
and degrades `pre_gateway_dispatch`. Disabling the plugin takes effect when the gateway restarts,
because Core does not remove middleware from a running Bolt app.

```yaml
plugins:
  enabled: [slack-threads]
  config:
    slack-threads:
      thread_participation_channels: [C0123456789]
```
