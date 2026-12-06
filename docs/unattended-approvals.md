# Unattended approvals

Hermes asks a person before it runs a command its scanners flag as dangerous
(a recursive delete, a container restart, a push to the default branch, and so
on). Some runs have nobody there to ask. This page says what the starter does
in those runs, what the opt-in `trusted-unattended-work` recipe changes, and
when to use it.

## The four settings

| Setting | Governs | Starter |
| --- | --- | --- |
| `approvals.mode` | runs with a person present (chat, CLI). `smart` lets the guardian model approve low-risk flagged commands and asks the person about the rest | `smart` |
| `approvals.single_query_mode` | single-query runs: `hermes chat -q`, including the runs Kanban workers use | `deny` |
| `approvals.cron_mode` | scheduled cron jobs | `deny` |
| `approvals.unattended_mode` | turns Hermes starts by itself (a Kanban wake, a background-process notification, a delegation result) and the `webhook`, `msgraph_webhook` and `api_server` surfaces | `deny` |

Each of the last three is `deny` or `approve`. The starter pins all three to
`deny` in the `doctrine-config` default, which is also Hermes' own default.
Children started with `delegate_task` follow a separate setting,
`delegation.subagent_auto_approve`, which nothing here changes.

## What deny and approve do

In the three unattended contexts there is no prompt and no guardian review.
The setting decides on the spot:

- **`deny`** refuses every flagged command and every action a plugin sends for
  approval. In a run Hermes started itself (a Kanban worker, cron, a wake) it
  also refuses remote repository writes even when they are not flagged: a push
  to the default branch, `gh pr merge`, `gh api` writes. The agent is told to
  find another way or leave the step for a person.
- **`approve`** runs them without a prompt.

Some refusals do not depend on these settings at all and still apply under
`approve`: the hardline blocklist (for example `rm -rf /`), deleting the
runtime Hermes boots from, piping a guessed password to `sudo -S`, your own
`approvals.deny` globs, and any command the scanner could not read to the end,
which only a person may approve.

## Turning on trusted unattended work

The `trusted-unattended-work` recipe sets `approvals.cron_mode: approve` and
`approvals.single_query_mode: approve` and nothing else. `unattended_mode`
stays `deny`. One line in your overlay's `fleet-config/defaults.yaml`:

```yaml
recipes: [trusted-unattended-work]
```

The setup check then reports `trusted-unattended-approvals: on`. One agent opts
out with `trusted-unattended-approvals: false` under `defaults:` in its
`fleet-config/agents/<name>.yaml` and keeps the doctrine's `deny`. Details:
[recipe](../recipes/trusted-unattended-work/).

### When to use it

- Agents that do autonomous coding through Kanban workers: open branches, push,
  run tests and containers, and merge through your own review gate. With `deny`
  those workers stop at the first flagged step.
- Scheduled jobs you wrote and trust, whose steps include flagged commands.
- You have set `approvals.deny` globs for the things that must never run
  unattended, and the agent's credentials are scoped to work you would let it
  do without asking.

### When not to

- Agents several people or untrusted senders can give work to: anyone who can
  start a Kanban task or a cron job on that agent then gets commands run
  without review.
- Agents holding production or administrator credentials whose changes no
  review gate catches.
- When you are unsure. Leave `deny`; the cost is that unattended runs stop and
  report instead of acting.

Keep `unattended_mode: deny` either way. A turn Hermes starts by itself, or a
webhook or API caller, is not a person's request, and refusing its flagged
steps is what stops a notification or an inbound payload from running
commands nobody asked for.
